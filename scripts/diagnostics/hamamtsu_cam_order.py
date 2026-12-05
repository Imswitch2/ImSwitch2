import ctypes as ct

dcam = ct.windll.dcamapi

count = ct.c_int32()

if not dcam.dcam_init(None, ct.byref(count), None):
    raise RuntimeError("DCAM initialization failed")

try:
    print(f"Detected {count.value} camera(s)\n")

    for index in range(count.value):
        print(f"cameraListIndex = {index}")

        for name, code in [
            ("Model", 0x04000104),
            ("Camera ID", 0x04000102),
        ]:
            buf = ct.create_string_buffer(256)

            if dcam.dcam_getmodelinfo(index, code, buf, len(buf)):
                print(f"  {name}: {buf.value.decode()}")
            else:
                print(f"  {name}: unavailable")

        print()

finally:
    dcam.dcam_uninit(None, None)