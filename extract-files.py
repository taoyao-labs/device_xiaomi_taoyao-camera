#!/usr/bin/env -S PYTHONPATH=../../../tools/extract-utils python3
#
# SPDX-FileCopyrightText: 2024 The LineageOS Project
# SPDX-License-Identifier: Apache-2.0
#

import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from extract_utils.elf_parser import ELFFile
from extract_utils.file import File
from extract_utils.fixups_blob import (
    blob_fixup,
    blob_fixups_user_type,
)
from extract_utils.main import (
    ExtractUtils,
    ExtractUtilsModule,
)

ALGOUP = 'system/lib64/libcamera_algoup_jni.xiaomi.so'
ALGOUP_BUILD_ID = bytes.fromhex('391aa68c3494e58e663f69e0605870f8')

namespace_imports = [
    'device/xiaomi/taoyao-camera',
    'hardware/qcom-caf/sm8350',
    'hardware/qcom-caf/wlan',
    'hardware/xiaomi',
    'vendor/qcom/opensource/commonsys/display',
    'vendor/qcom/opensource/commonsys-intf/display',
    'vendor/qcom/opensource/dataservices',
    'vendor/qcom/opensource/display',
]


def fix_algoup(ctx, file, file_path, *args, **kwargs):
    # patchelf can move segments without changing the build ID. Check the
    # complete getANativeWindow function before writing either fixup.
    with open(file_path, 'r+b') as lib:
        data = lib.read()
        if (data[:6] != b'\x7fELF\x02\x01'
                or data[16:20] != bytes.fromhex('0300 b700')):
            raise ValueError('Expected an AArch64 shared library')
        note = bytes.fromhex('04000000 10000000 03000000 474e5500')
        if note + ALGOUP_BUILD_ID not in data:
            raise ValueError('Unknown taoyao camera build ID')

        elf = ELFFile(lib)
        window, _ = elf.address_to_offset(0x9020, 0x2cc)
        init, _ = elf.address_to_offset(0xb808, 4)
        if window is None or init is None:
            raise ValueError('Missing taoyao camera code')

        # Keep the V11 postproc fix local to the V10 MI_open_lib call.
        v10 = bytes.fromhex('54 11 00 94')
        v11 = bytes.fromhex('07 00 00 14')
        if data[init:init + 4] not in (v10, v11):
            raise ValueError('Unknown taoyao postproc entry point')

        digest = sha256(data[window:window + 0x2cc]).hexdigest()
        if digest in {
            '0214c7aa24832b8fb70f04b935ba1a091a18154c14cf04e8d88891960d2dffb4',  # stock
            'a603011a55a8941205143af9a1b99bceccb8b1cef49c7ccc6daa9e1a443f0b29',  # old fixup
        }:
            # Adapt alioth-miuicamera 705bb15 to taoyao. At 0x9184 x8 holds
            # the non-null Surface*. Convert it as at 0x9278. Let libgui
            # supply the listener via native_window_api_connect so the call
            # no longer depends on a private Surface vtable slot.
            lib.seek(window + 0x164)
            lib.write(bytes.fromhex(
                'ff7f00a9'  # stp xzr, xzr, [sp]  (no listener references)
                '00410091'  # add x0, x8, #16    (ANativeWindow*)
                'a1018052'  # mov w1, #13        (NATIVE_WINDOW_API_CONNECT)
                '42008052'  # mov w2, #2         (NATIVE_WINDOW_API_CPU)
                '084c40f9'  # ldr x8, [x0, #152] (ANativeWindow::perform)
                '00013fd6'  # blr x8
                '31000014'  # b 0x9260           (JNI and Surface cleanup)
            ))
        elif digest not in {
            '0b42d323e5dc27d1f44dc9754854365342c7177275435e222c57ff51418a34cc',
            '669d9c6d295f74ce224cb017a580b25e4b007f1d840c901e53b8f400de641d99',
        }:
            raise ValueError(f'Unknown taoyao getANativeWindow: {digest}')
        if data[init:init + 4] == v10:
            lib.seek(init)
            lib.write(v11)


blob_fixups: blob_fixups_user_type = {
    'system/lib64/libmicampostproc_client.so': blob_fixup()
        .remove_needed('libhidltransport.so'),
    ALGOUP: blob_fixup()
        .call(fix_algoup, need_tmp_dir=False)
        .add_needed('libgui_shim_miuicamera.so'),
    'system/lib64/libcamera_mianode_jni.xiaomi.so': blob_fixup()
        .add_needed('libgui_shim_miuicamera.so'),
}  # fmt: skip

module = ExtractUtilsModule(
    'taoyao-camera',
    'xiaomi',
    blob_fixups=blob_fixups,
    namespace_imports=namespace_imports,
)


def fix_existing_camera():
    """Apply the same fixups to just the existing vendor library."""
    target = Path(module.vendor_path) / 'proprietary' / ALGOUP
    if target.is_symlink() or not target.is_file():
        raise ValueError(f'Expected a regular file at {target}')

    original = target.read_bytes()
    with TemporaryDirectory(dir=target.parent) as directory:
        staged = Path(directory) / target.name
        staged.write_bytes(original)
        module.fixup_module_file(File(ALGOUP), str(staged))
        result = staged.read_bytes()
        if result != original:
            staged.chmod(target.stat().st_mode & 0o777)
            if target.is_symlink() or target.read_bytes() != original:
                raise ValueError(f'File changed while patching: {target}')
            staged.replace(target)
            print(f'{target.name}: patched')
        else:
            print(f'{target.name}: already patched')
        print(f'SHA-256: {sha256(result).hexdigest()}')


if __name__ == '__main__':
    if sys.argv[1:] == ['--fix-camera']:
        try:
            fix_existing_camera()
        except (OSError, ValueError) as error:
            sys.exit(f'MIUI Camera: {error}')
    else:
        if sys.argv[1:] in (['--help'], ['-h']):
            print('  --fix-camera  Patch the existing taoyao camera library only.')
        utils = ExtractUtils.device(module)
        utils.run()
