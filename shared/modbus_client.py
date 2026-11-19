"""
Modbus TCP client wrapper for Sungrow SH-RS / SH-RT hybrid inverters.

Handles:
  - the "communication address = protocol address - 1" offset
    documented by Sungrow (registers.py always uses protocol addresses)
  - the low-word-first byte order Sungrow uses for 32-bit values
  - pymodbus's shifting keyword-argument name for the unit/slave id
    across versions (unit= / slave= / device_id=)

This deliberately has NO polling loop and NO retry/backoff logic of
its own - callers decide their own polling cadence. The WiNet-S2 on
these inverters is known to become unresponsive under sustained or
aggressive Modbus polling, so keep read intervals conservative
(seconds, not milliseconds) and avoid overlapping connections from
multiple tools at once.
"""

import sys

try:
    from pymodbus.client import ModbusTcpClient
    from pymodbus.exceptions import ConnectionException
except ImportError:
    print("Missing dependency. Install with: pip install pymodbus", file=sys.stderr)
    sys.exit(1)

import shared.registers as reg_catalog

ADDRESS_OFFSET = -1  # per Sungrow doc: communication address = protocol address - 1

# Some registers return a max-value sentinel instead of a real reading when
# the underlying data isn't available (e.g. Export power reads 2147483647 -
# 0x7FFFFFFF - when the inverter has no meter attached, rather than 0 or an
# error). Detected on the *raw* combined register value, before sign
# extension or scaling.
SENTINEL_UNSIGNED_VALUES = {0xFFFF, 0x7FFF, 0xFFFFFFFF, 0x7FFFFFFF}

# Errors that mean the TCP connection itself is gone, as opposed to the
# inverter answering one register with a Modbus exception. pymodbus 3.x does
# not notice a socket the WiNet-S2 has closed: connect() keeps returning True
# because the socket object still exists, and every request then fails with
# EPIPE until the socket is closed and reopened.
CONNECTION_ERRORS = (OSError, ConnectionException)


class ModbusConnectionLost(ConnectionError):
    """The Modbus TCP connection broke; reconnect before reading again."""


class SungrowModbusClient:
    def __init__(self, host, port=502, unit_id=1):
        self.host = host
        self.port = port
        self.unit_id = unit_id
        self.client = ModbusTcpClient(host, port=port)

    def connect(self):
        return self.client.connect()

    def close(self):
        self.client.close()

    def __enter__(self):
        if not self.connect():
            raise ConnectionError(f"Failed to connect to {self.host}:{self.port}")
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def _call_read(self, address, count):
        attempts = [
            lambda: self.client.read_input_registers(address, count=count, slave=self.unit_id),
            lambda: self.client.read_input_registers(address, count=count, device_id=self.unit_id),
            lambda: self.client.read_input_registers(address, count=count, unit=self.unit_id),
            lambda: self.client.read_input_registers(address, count, self.unit_id),
            lambda: self.client.read_input_registers(address, count=count),
        ]
        last_exc = None
        for attempt in attempts:
            try:
                return attempt()
            except TypeError as e:
                last_exc = e
                continue
        raise RuntimeError(f"No compatible read_input_registers() signature found: {last_exc}")

    def _call_write(self, address, value):
        attempts = [
            lambda: self.client.write_register(address, value, slave=self.unit_id),
            lambda: self.client.write_register(address, value, device_id=self.unit_id),
            lambda: self.client.write_register(address, value, unit=self.unit_id),
            lambda: self.client.write_register(address, value, self.unit_id),
            lambda: self.client.write_register(address, value),
        ]
        last_exc = None
        for attempt in attempts:
            try:
                return attempt()
            except TypeError as e:
                last_exc = e
                continue
        raise RuntimeError(f"No compatible write_register() signature found: {last_exc}")

    @staticmethod
    def _raw_unsigned(registers):
        """Combine 1 or 2 16-bit registers into an unsigned int, low word first."""
        if len(registers) == 1:
            return registers[0]
        return (registers[1] << 16) + registers[0]

    @staticmethod
    def _decode(registers, signed):
        """Combine 1 or 2 16-bit registers. Low word first, per Sungrow doc."""
        if len(registers) == 1:
            val = registers[0]
            if signed and val >= 0x8000:
                val -= 0x10000
            return val
        val = (registers[1] << 16) + registers[0]
        if signed and val >= 0x80000000:
            val -= 0x100000000
        return val

    def read(self, register):
        """
        Read one Register (see registers.py) and return its scaled value.
        Raises RuntimeError on a Modbus-level error (e.g. illegal address -
        some registers aren't exposed over the WiNet-S2's Modbus gateway
        even though they exist in the protocol doc), or if the register
        returns a known "no data available" sentinel value (see
        SENTINEL_UNSIGNED_VALUES above) rather than a real reading.
        """
        addr = register.address + ADDRESS_OFFSET
        result = self._call_read(addr, register.count)
        if result.isError():
            raise RuntimeError(f"Modbus error reading '{register.name}' (address {addr}): {result}")
        raw_unsigned = self._raw_unsigned(result.registers)
        if raw_unsigned in SENTINEL_UNSIGNED_VALUES:
            raise RuntimeError(
                f"No data available for '{register.name}' (sentinel value "
                f"0x{raw_unsigned:X} - register exists but has nothing to report, "
                f"e.g. no meter or battery attached)"
            )
        raw = self._decode(result.registers, register.signed)
        return raw * register.scale

    def read_many(self, registers):
        """
        Read a list of Registers. Returns a dict of name -> (value, error).
        Register-level failures (Modbus exception responses, sentinel
        values) are captured per register so one bad register doesn't abort
        the whole batch. A broken connection is different: the socket is
        closed and ModbusConnectionLost is raised, because every remaining
        read would fail the same way and the caller has to reconnect.
        """
        out = {}
        for reg in registers:
            try:
                out[reg.name] = (self.read(reg), None)
            except CONNECTION_ERRORS as e:
                self.close()
                raise ModbusConnectionLost(f"Connection lost reading '{reg.name}': {e}") from e
            except Exception as e:
                out[reg.name] = (None, str(e))
        return out

    def write(self, register, raw_value):
        """
        Write a raw integer value to a holding register. No scaling is
        applied here - pass the raw register value (e.g. 0xAA, not a
        percentage). Callers are responsible for using this deliberately;
        see control_sh5_0rs.py for the guarded CLI entry point.
        """
        addr = register.address + ADDRESS_OFFSET
        result = self._call_write(addr, raw_value)
        if result.isError():
            raise RuntimeError(f"Modbus error writing '{register.name}' (address {addr}): {result}")
        return result
