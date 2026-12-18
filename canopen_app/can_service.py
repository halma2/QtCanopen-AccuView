import struct
import threading
import time
from can import CanError
from canopen import Network, SdoCommunicationError

from canopen_app import application_controller


class CanService:
    def __init__(
        self,
        eds_path: str,
        g_count: int = 16,
        v_count: int = 12,
        t_count: int = 2,
    ):
        self.group_count = g_count
        self.v_count = v_count
        self.t_count = t_count
        self.port = ""
        self.connected = False
        self._connection_lock = threading.RLock()
        self.eds_path = eds_path
        self._create_network()

    def _create_network(self):
        self.network = Network()
        try:
            self.node = self.network.add_node(1, self.eds_path)
        except (FileNotFoundError, ValueError):
            raise

    def is_slcan_bt_ready(self) -> bool:
        import serial #todo: maradjon itt?
        try:
            with serial.Serial(self.port, baudrate=115200, timeout=0.5, write_timeout=0.5) as ser:
                ser.reset_input_buffer()
                ser.write(b"V\r")  # Standard SLCAN command: Get hardware/firmware version
                response = ser.read(1)  # Must receive at least 1 byte (e.g., 'V' or '\x07' bell)
                return len(response) > 0
        except (serial.SerialException, serial.SerialTimeoutException):
            raise ConnectionError

    def connect(self):
        with self._connection_lock:
            if self.connected:
                return
            try:
                if not application_controller.is_android_platform():
                    if not self.is_slcan_bt_ready():
                        raise OSError(f"SLCAN device at {self.port} is not ready")
                self.network.connect(bustype="slcan", channel=self.port, bitrate=250_000, sleep_after_open=0)
            except (CanError, OSError, ValueError, ConnectionError):
                self._release_broken_connection()
                raise
            self.connected = True
    
    def read_measurement(self):
        with self._connection_lock:
            max_attempts = 2
            for attempt in range(max_attempts):
                try:
                    return self.read_decode_sdo()
                except SdoCommunicationError:
                    if attempt == max_attempts - 1:
                        raise
                    self.disconnect()
                    time.sleep(0.5)
                    self._create_network()
                    self.connect()

    def read_decode_sdo(self):
        """Az eds-ben levő indexeken levő SDO üzeneteket kéri le CAN buszon és a megfelelő mértékegységre alaktíja át"""
        voltage_bytes = self.node.sdo["Voltage"].raw
        temperature_bytes = self.node.sdo["Temperature"].raw

        voltage_count = CanService.word_count(voltage_bytes, "Voltage")
        temperature_count = CanService.word_count(temperature_bytes, "Temperature")
        if voltage_count == 0 or voltage_count % self.v_count:
            raise ValueError(
                "Voltage data contains an invalid number of values: "
                f"{voltage_count}"
            )

        group_count = voltage_count // self.v_count
        expected_temperature_count = group_count * self.t_count
        if temperature_count != expected_temperature_count:
            raise ValueError(
                "Temperature data contains an unexpected number of values: "
                f"{temperature_count}; expected {expected_temperature_count}"
            )

        self.group_count = group_count
        v_arr = struct.unpack(f"<{voltage_count}H", voltage_bytes)
        t_arr = struct.unpack(f"<{temperature_count}H", temperature_bytes)
        v_converted = [float(i) / 10000 for i in v_arr]
        t_converted = [(float(i) - 32768) / 10 for i in t_arr]
        return v_converted, t_converted

    @staticmethod
    def word_count(raw_data: bytes, name: str) -> int:
        """Meghatározza a cella csoport számot a byte adatok méretéből."""
        if len(raw_data) % 2:
            raise ValueError(f"{name} data has an odd byte length: {len(raw_data)}")
        return len(raw_data) // 2

    def disconnect(self):
        with self._connection_lock:
            if not self.connected:
                return
            try:
                try:
                    self.network.sync.stop()
                except (CanError, OSError, RuntimeError):
                    pass
            finally:
                try:
                    self.network.disconnect()
                except (CanError, OSError, RuntimeError):
                    pass
                finally:
                    self._release_broken_connection()

    def _release_broken_connection(self):
        self.connected = False
        self.network.bus = None
