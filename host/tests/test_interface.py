"""Tests for interface-level vendor control requests (recom.interface and
recom.backend.usb.USBInterface) and RecomDevice's interface lookup, against
fake libusb objects.

    cd host && pytest
"""

import pytest
import usb1

from recom.backend.usb import CTRL_REQ, USBInterface
from recom.device import RecomDevice
from recom.exceptions import RecomDeviceException
from recom.interface import RecomInterface


class FakeEndpoint:
    def __init__(self, address):
        self.address = address

    def getAddress(self):
        return self.address


class FakeSetting:
    def __init__(self, number, subclass=0x01, protocol=0x02):
        self.number = number
        self.subclass = subclass
        self.protocol = protocol

    def getNumber(self):
        return self.number

    def getClass(self):
        return 0xFF

    def getSubClass(self):
        return self.subclass

    def getProtocol(self):
        return self.protocol

    def getDescriptor(self):
        return 4

    def iterEndpoints(self):
        return iter([FakeEndpoint(0x81), FakeEndpoint(0x01)])


class FakeHandle:
    """A usb1.USBDeviceHandle: records control transfers, can fail them."""

    def __init__(self, error=None):
        self.error = error
        self.calls = []

    def getSupportedLanguageList(self):
        return [0x0409]

    def getStringDescriptor(self, index, lang_id):
        return "Generic"

    def claimInterface(self, number):
        pass

    def controlRead(self, request_type, request, value, index, length, timeout):
        self.calls.append(("in", request_type, request, value, index, length))
        if self.error:
            raise self.error
        return b"\x01\x02"

    def controlWrite(self, request_type, request, value, index, data, timeout):
        self.calls.append(("out", request_type, request, value, index, data))
        if self.error:
            raise self.error
        return len(data)


def interface(number=3, error=None):
    handle = FakeHandle(error)
    return handle, USBInterface(handle, FakeSetting(number))


# -- control requests go to the interface they are made on ------------------------


def test_control_read_addresses_its_own_interface():
    handle, itf = interface(number=3)
    assert itf.controlRead(0x10, value=7, dataLen=2) == b"\x01\x02"
    assert handle.calls == [("in", CTRL_REQ.INTERFACE_VENDOR_IN, 0x10, 7, 3, 2)]


def test_control_write_addresses_its_own_interface():
    handle, itf = interface(number=2)
    assert itf.controlWrite(0x11, data=b"ab", value=5) == 2
    assert handle.calls == [("out", CTRL_REQ.INTERFACE_VENDOR_OUT, 0x11, 5, 2, b"ab")]


def test_an_explicit_index_is_sent_as_given():
    handle, itf = interface(number=2)
    itf.controlWrite(0x11, index=0)
    itf.controlRead(0x10, index=9)
    assert [c[4] for c in handle.calls] == [0, 9]


def test_recom_interface_passes_requests_to_its_own_interface():
    handle, itf = interface(number=4)
    wrapper = RecomInterface(None, itf)
    wrapper.controlWrite(0x20, value=1)
    wrapper.controlRead(0x21)
    assert [c[4] for c in handle.calls] == [4, 4]


# -- errors ------------------------------------------------------------------------


@pytest.mark.parametrize("method", ["controlRead", "controlWrite"])
def test_a_stall_is_a_rejected_request(method):
    _handle, itf = interface(error=usb1.USBErrorPipe())
    with pytest.raises(RecomDeviceException.RequestRejected):
        getattr(itf, method)(0x10)


@pytest.mark.parametrize("method", ["controlRead", "controlWrite"])
def test_other_usb_errors_are_transport_errors(method):
    # controlWrite used to raise NameError here (a bare except naming `e`).
    _handle, itf = interface(error=usb1.USBErrorNoDevice())
    with pytest.raises(RecomDeviceException.TransportException) as exc:
        getattr(itf, method)(0x10)
    assert not isinstance(exc.value, RecomDeviceException.RequestRejected)


# -- RecomDevice.getInterfaceHandleFromNumber ---------------------------------------


class FakeBackend:
    def __init__(self, interfaces):
        self.interfaces = interfaces

    def get_interface_list(self):
        return [[0xFF, i.itf_subclass, i.itf_protocol, i.itf_str] for i in self.interfaces]

    def get_interface(self, identifier):
        # The USB backend's lookup: an int is a position in the list.
        if isinstance(identifier, int):
            return self.interfaces[identifier]
        return None


def device_with(backend):
    device = RecomDevice.__new__(RecomDevice)
    device._comsBackend = backend
    return device


def test_interface_handle_from_number():
    _h, first = interface(number=1)
    _h, second = interface(number=2)
    device = device_with(FakeBackend([first, second]))
    try:
        handle = device.getInterfaceHandleFromNumber(1)
        assert handle._handle is second
    finally:
        device._comsBackend = None


@pytest.mark.parametrize("number", [2, -1])
def test_interface_number_out_of_range(number):
    _h, only = interface(number=1)
    device = device_with(FakeBackend([only, only]))
    try:
        with pytest.raises(RecomDeviceException.InterfaceNumOutOfRange):
            device.getInterfaceHandleFromNumber(number)
    finally:
        device._comsBackend = None
