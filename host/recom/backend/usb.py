import enum
import time

import usb1

from recom.backend.backend import DeviceIdentity, RecomBackend, RecomDeviceDescriptor
from recom.exceptions import RecomDeviceException

# How often the bus is re-scanned while waiting for a device to go away or
# come back (e.g. across a firmware-update reboot).
USB_POLL_INTERVAL = 0.1

def _to_device_descriptor(device)-> RecomDeviceDescriptor:
    device_id = (device.getVendorID(), device.getProductID())
    device_path = (device.getPortNumberList(),)
    return RecomDeviceDescriptor("usb", device_id, device_path)

def _device_is_hub(device):
    # Check if the device class code is 0x09 (Hub) and subclass code is 0x00
    return device.getDeviceClass() == 0x09 and device.getDeviceSubClass() == 0x00

def _find_usb_devices(vid=None, pid=None, find_all=False):
    dev_list = []
    with usb1.USBContext() as ctx:
        for dev in ctx.getDeviceList():
            dev_match = None
            if vid and pid:
                if dev.getVendorID() == vid and dev.getProductID() == pid:
                    dev_match = dev
            elif vid:
                if dev.getVendorID() == vid:
                    dev_match = dev
            elif pid:
                if dev.getProductID() == pid:
                    dev_match = dev
            if dev_match:
                if find_all:
                    # Add all found devices to list
                    be_dev = _to_device_descriptor(dev_match)
                    dev_list.append(be_dev)
                else:
                    # Return first match
                    return _to_device_descriptor(dev_match)
        return dev_list

def find_device_by_id(vid_pid):
    """Helper function to find a USB device based on its VID/PID combination.

    The VID/PID can be either a string or a tuple. If there are multiple
    devices matching the specified VID/PID, a list of all matches is returned.
    If no matches are found, None is returned.
    """
    if isinstance(vid_pid, tuple):
        vid = vid_pid[0]
        pid = vid_pid[1]
    elif isinstance(vid_pid, str):
        if ':' in vid_pid:
            vp_parts = vid_pid.split(':', 1)
            vid = int(vp_parts[0].strip(), 16) if len(vp_parts[0]) else None
            pid = int(vp_parts[1].strip(), 16) if len(vp_parts[1]) else None
        else:
            vid = int(vid_pid.strip(), 16)
            pid = None
    if vid is not None and pid is not None:
        return _find_usb_devices(find_all=True, vid=vid, pid=pid)
    elif vid is not None:
        return _find_usb_devices(find_all=True, vid=vid)
    elif pid is not None:
        return _find_usb_devices(find_all=True, pid=pid)
    return None

def find_device_by_serial(serial: str)-> RecomDeviceDescriptor:
    """Helper function to find a device by its serial number. A partial serial
    number match is possible.

    If there are more than one USB device matching the serial number,
    only the first match will be returned.
    If there are no matches, None is returned.
    """
    with usb1.USBContext() as ctx:
        for device in ctx.getDeviceIterator(skip_on_error=True):
            try:
                if serial in device.getSerialNumber():
                    return _to_device_descriptor(device)
            except Exception:
                continue
        return None

def get_all_usb_devices()-> list:
    """Helper function to get a list of all connected USB devices

    Devices in the list are represented as RecomDeviceDescriptor
    objects.
    If there are no devices present, and empty list is returned.
    """
    with usb1.USBContext() as ctx:
        dev_list = []
        for dev in ctx.getDeviceList():
            if not _device_is_hub(dev):
                be_dev = _to_device_descriptor(dev)
                dev_list.append(be_dev)
        return dev_list

def get_vid_pid_on_port(port_path)-> tuple:
    """Helper function to get the VID/PID of a connected device at the given
    USB port path. The VID/PID is returned as a tuple

    If no device is present at the specified path then this will return None.
    """
    with usb1.USBContext() as ctx:
        for dev in ctx.getDeviceList():
            if dev.getPortNumberList() == port_path:
                return (dev.getVendorID(), dev.getProductID())
    return None

def _usb_location(dev) -> tuple:
    """Bus number and port chain: where a device is plugged in."""
    return (dev.getBusNumber(), tuple(dev.getPortNumberList()))


def _find_at(ctx, identity: DeviceIdentity):
    """The device currently attached at identity's location, if any."""
    for dev in ctx.getDeviceIterator(skip_on_error=True):
        try:
            if _usb_location(dev) == identity.location:
                return dev
        except usb1.USBError:
            continue
    return None


def _open_matches(dev, identity: DeviceIdentity) -> bool:
    """Whether ``dev`` is identity's device and can be opened now. Opening
    can fail for a moment after a device appears -- udev permissions on
    Linux, WinUSB driver load on Windows -- which counts as "not yet"."""
    if (dev.getVendorID(), dev.getProductID()) != tuple(identity.dev_id):
        return False
    try:
        handle = dev.open()
    except usb1.USBError:
        return False
    try:
        if identity.serial is not None:
            try:
                return handle.getSerialNumber() == identity.serial
            except usb1.USBError:
                return False
        return True
    finally:
        handle.close()


def wait_for_usb_disconnect(identity: DeviceIdentity, timeout: float) -> bool:
    """Waits until nothing is attached at identity's location any more, or
    something with a different device address is (it already re-attached).
    Returns False on timeout."""
    deadline = time.monotonic() + timeout
    while True:
        with usb1.USBContext() as ctx:
            dev = _find_at(ctx, identity)
            if dev is None or dev.getDeviceAddress() != identity.instance:
                return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(USB_POLL_INTERVAL)


def wait_for_usb_reconnect(identity: DeviceIdentity, timeout: float):
    """Waits until identity's device is attached again and can be opened.

    Looks at the same bus location first (same VID:PID, and the same serial
    number if one is known). If the device has a serial number, it is also
    found if it comes back on a different port. Returns a
    RecomDeviceDescriptor, or None on timeout.
    """
    deadline = time.monotonic() + timeout
    while True:
        with usb1.USBContext() as ctx:
            dev = _find_at(ctx, identity)
            if dev is not None and _open_matches(dev, identity):
                return _to_device_descriptor(dev)
            if identity.serial is not None:
                for dev in ctx.getDeviceIterator(skip_on_error=True):
                    try:
                        if _open_matches(dev, identity):
                            return _to_device_descriptor(dev)
                    except usb1.USBError:
                        continue
        if time.monotonic() >= deadline:
            return None
        time.sleep(USB_POLL_INTERVAL)


class CTRL_REQ(enum.IntEnum):
    DEVICE_VENDOR_OUT = 0x40
    DEVICE_VENDOR_IN = 0xC0
    INTERFACE_VENDOR_OUT = 0x41
    INTERFACE_VENDOR_IN = 0xC1


class USBDevice(RecomBackend):

    CLASS_VENDOR = 255

    def __init__(self, device_descriptor: RecomDeviceDescriptor):
        self.usb_ctx = usb1.USBContext().open()
        self.handle = self._get_dev_handle_from_descriptor(device_descriptor)
        if self.handle is None:
            raise Exception(f"Unable to find device {device_descriptor}")
        self.dev = None
        self.interfaces = []

    def __del__(self):
        self.usb_ctx.close()

    def __repr__(self):
        return "USB Device 0x%04X:0x%04X" % (self.handle.getVendorID(), self.handle.getProductID())

    def _get_dev_handle_from_descriptor(self, descriptor):
        if descriptor.type != 'usb':
            return None
        for dev in self.usb_ctx.getDeviceList():
            try:
                if dev.getPortNumberList() != descriptor.dev_path[0]:
                    continue
                if dev.getVendorID() != descriptor.dev_id[0]:
                    continue
                if dev.getProductID() != descriptor.dev_id[1]:
                    continue
                return dev
            except Exception:
                pass
        return None

    @classmethod
    def type(cls):
        return "usb"

    @classmethod
    def find(cls, **kwargs) -> list:
        """Returns a list of all USB devices matching the provided constraings.

        If no constraints are provided, all USB devices will be returned.
        """
        if "id" in kwargs and kwargs["id"] is not None:
            return find_device_by_id(kwargs["id"])
        elif "serial" in kwargs and kwargs["serial"] is not None:
            # find() returns a list, but find_device_by_serial returns only a single device.
            # So we need to make it a list before returning
            return [find_device_by_serial(kwargs["serial"])]
        else:
            return get_all_usb_devices()

    def open(self):
        try:
            self.dev = self.handle.open()
        except usb1.USBError as e:
            if e.value == -3:
                raise RecomDeviceException.AccessDenied(e)
            else:
                raise RecomDeviceException.Generic(e)

        # Find all interfaces. bInterfaceClass == VENDOR_SPECIFIC alone
        # doesn't identify a RECom interface -- RECom's own firmware-side
        # registration (recom_usb_generic/cdc_interface_register()) lets
        # the application choose the subclass/protocol values freely, so
        # they carry no RECom-specific marker. What every RECom-registered
        # interface *does* always have is exactly one bulk OUT and one
        # bulk IN endpoint, so that's used as a proxy to tell them apart
        # from any other vendor-specific interface the device may expose
        # (e.g. a data path unrelated to RECom) -- otherwise such an
        # interface would be picked up here and trip USBInterface's
        # endpoint-pair assumption below.
        for config in self.handle.iterConfigurations():
            for interface in config.iterInterfaces():
                for setting in interface.iterSettings():
                    if setting.getClass() == self.CLASS_VENDOR and \
                            len(list(setting.iterEndpoints())) == 2:
                        self.interfaces.append(USBInterface(self.dev, setting))

    def close(self):
        if self.dev:
            try:
                self.dev.close()
            except Exception as e:
                pass
            finally:
                self.dev = None

    def read(self, request, value=0, index=0, dataLen=512, timeout=1000):
        try:
            return self.dev.controlRead(CTRL_REQ.DEVICE_VENDOR_IN, request, value, index,
                                        dataLen, timeout)
        except usb1.USBErrorPipe as e:
            raise RecomDeviceException.RequestRejected(e) from None
        except usb1.USBError as e:
            raise RecomDeviceException.TransportException(e) from None

    def write(self, request, data=b'', value=0, index=0, timeout=1000):
        try:
            return self.dev.controlWrite(CTRL_REQ.DEVICE_VENDOR_OUT, request, value, index,
                                         data, timeout)
        except usb1.USBErrorPipe as e:
            raise RecomDeviceException.RequestRejected(e) from None
        except usb1.USBError as e:
            raise RecomDeviceException.TransportException(e) from None

    def get_interface_list(self):
        itf_list = []
        for itf in self.interfaces:
            itf_list.append([itf.itf_class, itf.itf_subclass,
                             itf.itf_protocol, itf.itf_str])
        return itf_list

    def get_interface(self, itf_identifier):
        if isinstance(itf_identifier, int):
            # Interface index
            return self.interfaces[itf_identifier]
        elif isinstance(itf_identifier, tuple):
            # Interface subclass/protocol tuple
            for itf in self.interfaces:
                if itf.itf_subclass == itf_identifier[0] and \
                   itf.itf_protocol == itf_identifier[1]:
                    return itf
        elif isinstance(itf_identifier, str):
            # Interface description string
            for itf in self.interfaces:
                if itf_identifier in itf.itf_str:
                    return itf
        return None

    def get_identity(self) -> DeviceIdentity:
        serial = None
        try:
            serial = self.dev.getSerialNumber() if self.dev else self.handle.getSerialNumber()
        except usb1.USBError:
            pass
        return DeviceIdentity(
            type="usb",
            dev_id=(self.handle.getVendorID(), self.handle.getProductID()),
            location=_usb_location(self.handle),
            serial=serial or None,
            instance=self.handle.getDeviceAddress(),
        )

    @classmethod
    def wait_for_disconnect(cls, identity: DeviceIdentity, timeout: float) -> bool:
        return wait_for_usb_disconnect(identity, timeout)

    @classmethod
    def wait_for_reconnect(cls, identity: DeviceIdentity, timeout: float):
        return wait_for_usb_reconnect(identity, timeout)

    def get_device_path(self):
        """Returns a backend-specific USB device path that is unique for this device"""
        usb_bus = self.handle.getBusNumber()
        port_number_list = self.handle.getPortNumberList()
        path = f'{usb_bus}-{".".join(map(str, port_number_list))}'
        return path


class USBInterface():

    EP_ATTR_CONTROL = 0
    EP_ATTR_ISO = 1
    EP_ATTR_BULK = 2
    EP_ATTR_INT = 3

    def __init__(self, dev_handle, itf_setting):
        self.dev = dev_handle
        self.itf = itf_setting
        self.itf_idx = itf_setting.getNumber()
        self.itf_class = self.itf.getClass()
        self.itf_subclass = self.itf.getSubClass()
        self.itf_protocol = self.itf.getProtocol()
        (lang_id, ) = self.dev.getSupportedLanguageList()
        str_desc_idx = itf_setting.getDescriptor()
        self.itf_str = self.dev.getStringDescriptor(str_desc_idx, lang_id)

        self.ep_out, self.ep_in = sorted(ep.getAddress() for ep in self.itf.iterEndpoints())

        self.dev.claimInterface(self.itf.getNumber())


    def __repr__(self):
        return "%s: Subclass=%d, Protocol=%d, EP_OUT=0x%02X, EP_IN=0x%02X" % \
                    (self.itf_str, self.itf_subclass, self.itf_protocol,
                     self.ep_out, self.ep_in)

    @property
    def itf_string(self):
        return self.itf_str

    # Interface-recipient requests: the device routes them by wIndex, which
    # the USB spec makes the interface number. index=None (the default)
    # addresses this interface; anything else is sent as given.
    def _index(self, index):
        return self.itf_idx if index is None else index

    def controlRead(self, request, value=0, index=None, dataLen=512, timeout=1000):
        try:
            return self.dev.controlRead(CTRL_REQ.INTERFACE_VENDOR_IN, request, value,
                                        self._index(index), dataLen, timeout)
        except usb1.USBErrorPipe as e:
            raise RecomDeviceException.RequestRejected(e) from None
        except usb1.USBError as e:
            raise RecomDeviceException.TransportException(e) from None

    def controlWrite(self, request, data=b'', value=0, index=None, timeout=1000):
        try:
            return self.dev.controlWrite(CTRL_REQ.INTERFACE_VENDOR_OUT, request, value,
                                         self._index(index), data, timeout)
        except usb1.USBErrorPipe as e:
            raise RecomDeviceException.RequestRejected(e) from None
        except usb1.USBError as e:
            raise RecomDeviceException.TransportException(e) from None

    def read(self, dataLen=64, timeout=1000):
        try:
            data = self.dev.bulkRead(self.ep_in, dataLen, timeout)
        except Exception as e:
            raise RecomDeviceException.TransportException(e)
        else:
            return data

    def write(self, data, timeout=1000):
        try:
            status = self.dev.bulkWrite(self.ep_out, data, timeout)
        except Exception as e:
            raise RecomDeviceException.TransportException(e)
        else:
            return status
