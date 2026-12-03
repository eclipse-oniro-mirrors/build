#!/usr/bin/env python3
# coding: utf-8
#
# Copyright (c) 2023-2024 Huawei Device Co., Ltd.
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import os
import subprocess
import argparse
import sys
import shutil
import tempfile


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument('--src-idl', required=True, help='idl source file')
    parser.add_argument('--dst-path', required=True, help='the converted target path')
    parser.add_argument('--dst-file', required=True, help='the converted target file')
    parser.add_argument('--idl-tool-path', required=True, help='path of the idl conversion tool')
    parser.add_argument('--log-domainid', help='hilog domain id')
    parser.add_argument('--log-tag', help='hilog tag')
    parser.add_argument('--hitrace', help='hitrace switch, default off')
    parser.add_argument('--language', help='language switch, default cpp')
    parser.add_argument('--client-enable', help='gen client code')
    arguments = parser.parse_args()
    return arguments


def run_command(cmd, execution_path):
    print("cmd:", " ".join(cmd))
    print("execution_path:", execution_path)
    # Use subprocess.run and let stdout/stderr inherit so the child never
    # blocks on a full pipe buffer (Popen+PIPE without draining can deadlock
    # when the idl tool emits more than the OS pipe capacity).
    result = subprocess.run(cmd, cwd=execution_path)
    return result.returncode


def _compare_file_contents(fa, fb):
    while True:
        ba = fa.read(65536)
        bb = fb.read(65536)
        if ba != bb:
            return False
        if not ba:
            return True


def files_identical(path_a, path_b):
    """Compare two files byte-by-byte. Returns True if identical."""
    try:
        with open(path_a, 'rb') as fa, open(path_b, 'rb') as fb:
            if os.path.getsize(path_a) != os.path.getsize(path_b):
                return False
            return _compare_file_contents(fa, fb)
    except OSError:
        return False


def ensure_dst_path(dst_path):
    if not os.path.exists(dst_path):
        os.makedirs(dst_path, 0o750, exist_ok=True)


def resolve_gen_language(language):
    if language == "rust":
        return "-gen-rust"
    if language == "ts":
        return "-gen-ts"
    return "-gen-cpp"


def build_idl_command(input_arguments, tmp_dst_dir, src_idl, gen_language):
    cmd = [os.path.join(".", "idl"), gen_language, "-d", tmp_dst_dir, "-c", src_idl]
    if input_arguments.log_domainid:
        cmd += ['-log-domainid', input_arguments.log_domainid]
    if input_arguments.log_tag:
        cmd += ['-log-tag', input_arguments.log_tag]
    if input_arguments.hitrace:
        cmd += ['-t', input_arguments.hitrace]
    if input_arguments.client_enable == 'true':
        cmd += ['-client-enable']
    return cmd


def run_idl_generation(input_arguments, tmp_dst_dir, src_idl_list, gen_language):
    for src_idl in src_idl_list:
        cmd = build_idl_command(input_arguments, tmp_dst_dir, src_idl, gen_language)
        ret = run_command(cmd, input_arguments.idl_tool_path)
        if ret != 0:
            return ret
    return 0


def move_file_if_changed(tmp_file, dst_file):
    if os.path.exists(dst_file) and files_identical(tmp_file, dst_file):
        os.remove(tmp_file)
        return False
    os.makedirs(os.path.dirname(dst_file), exist_ok=True)
    shutil.move(tmp_file, dst_file)
    return True


def move_generated_outputs(tmp_root, device_dir):
    # Move each generated file into place only when its content differs from
    # the existing output. Unchanged files keep their original mtime, avoiding
    # spurious downstream rebuilds.
    #
    # The temporary root mirrors the device output dir one-to-one, so a file's
    # path relative to the temporary root is exactly its path relative to the
    # device dir. This also covers files the idl tool writes OUTSIDE "-d" (e.g.
    # callbacks declared in a sibling source dir land in "-d/../<sibling>"),
    # because the mirror reproduces that same relative layout. It additionally
    # covers generated files whose names differ from the GN template's declared
    # outputs (e.g. "iv_a_stream.h" vs "iva_stream.h").
    for root, dirs, files in os.walk(tmp_root):
        for fname in files:
            tmp_file = os.path.join(root, fname)
            rel = os.path.relpath(tmp_file, tmp_root)
            dst_file = os.path.normpath(os.path.join(device_dir, rel))
            move_file_if_changed(tmp_file, dst_file)


def check_declared_outputs(dst_file_list):
    # A missing declared output keeps ninja re-running this action every build
    # (incremental build never settles) and usually signals a mismatch between
    # the GN template's outputs list and what the tool actually emits (e.g. an
    # idl target that enables client_enable but the tool does not generate
    # *_client.cpp for that idl).
    for dst_file in dst_file_list:
        if not os.path.exists(os.path.abspath(dst_file)):
            print(
                "WARNING: idl_gen_interface declared output was not "
                "generated by the idl tool: {}".format(dst_file),
                file=sys.stderr,
            )


def idl_gen_interface(input_arguments):
    ensure_dst_path(input_arguments.dst_path)

    dst_file_list = input_arguments.dst_file.split(',')

    dst_path_abs = os.path.abspath(input_arguments.dst_path)

    gen_language = resolve_gen_language(input_arguments.language)

    src_idl_list = input_arguments.src_idl.split(",")

    # Generate into a temporary directory first, then only replace outputs that
    # actually changed. This preserves mtime of unchanged files so that ninja's
    # incremental build does not cascade-rebuild downstream .o targets.
    #
    # The temporary directory is a sibling of the device output dir, named
    # "<device>_tmp_<random>", and mirrors the device dir layout exactly
    # (e.g. ".../<device>_tmp_xxxx/gen/..."). The idl tool may write files
    # OUTSIDE the -d directory: for callbacks declared in a sibling .idl dir it
    # writes to "-d/../<sibling_dir>". Because the mirror reproduces the real
    # device layout, such files still land inside the temporary root, and can
    # be moved back by a plain relative-path mapping.
    gen_marker = os.sep + "gen" + os.sep
    gen_idx = dst_path_abs.find(gen_marker)
    if gen_idx != -1:
        device_dir = dst_path_abs[:gen_idx]
    else:
        device_dir = os.path.dirname(dst_path_abs)
    rel_dst = os.path.relpath(dst_path_abs, device_dir)

    tmp_root = tempfile.mkdtemp(
        prefix=os.path.basename(device_dir) + "_tmp_",
        dir=os.path.dirname(device_dir),
    )
    tmp_dst_dir = os.path.join(tmp_root, rel_dst)
    os.makedirs(tmp_dst_dir)
    try:
        all_ret = run_idl_generation(input_arguments, tmp_dst_dir, src_idl_list, gen_language)
        if all_ret != 0:
            return all_ret

        move_generated_outputs(tmp_root, device_dir)
        check_declared_outputs(dst_file_list)

        return 0
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == '__main__':
    sys.exit(idl_gen_interface(parse_args()))
