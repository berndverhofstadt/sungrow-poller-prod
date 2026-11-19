import unittest
from unittest.mock import MagicMock

from pymodbus.exceptions import ConnectionException

import shared.registers as reg_catalog
from shared.modbus_client import ModbusConnectionLost, SungrowModbusClient


def register_by_name(name):
    return next(register for register in reg_catalog.READ_REGISTERS if register.name == name)


def client_with(read_side_effect):
    client = SungrowModbusClient("127.0.0.1")
    client.client = MagicMock()
    client.client.read_input_registers.side_effect = read_side_effect
    return client


def response(registers=None, error=False):
    result = MagicMock()
    result.isError.return_value = error
    result.registers = registers or []
    return result


class ReadManyTests(unittest.TestCase):
    REGISTERS = [register_by_name("Battery level (SOC)"), register_by_name("Battery state of health")]

    def test_dead_socket_aborts_the_batch_and_drops_the_connection(self):
        # pymodbus keeps a socket the gateway has already closed and reports
        # it as connected, so every later read fails with the same EPIPE.
        client = client_with(BrokenPipeError(32, "Broken pipe"))

        with self.assertRaises(ModbusConnectionLost):
            client.read_many(self.REGISTERS)

        client.client.close.assert_called_once()
        self.assertEqual(client.client.read_input_registers.call_count, 1)

    def test_pymodbus_connection_exception_is_a_lost_connection(self):
        client = client_with(ConnectionException("Failed to connect"))

        with self.assertRaises(ModbusConnectionLost):
            client.read_many(self.REGISTERS)

        client.client.close.assert_called_once()

    def test_modbus_error_response_stays_per_register(self):
        client = client_with([response(error=True), response([975])])

        results = client.read_many(self.REGISTERS)

        self.assertIsNone(results["Battery level (SOC)"][0])
        self.assertIn("Modbus error", results["Battery level (SOC)"][1])
        self.assertAlmostEqual(results["Battery state of health"][0], 97.5)
        client.client.close.assert_not_called()


if __name__ == "__main__":
    unittest.main()
