#!/usr/bin/env python
# coding: utf-8
# Copyright (c) 2021 Huawei Device Co., Ltd.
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

import sys
import argparse
import subprocess
import os
import shlex

FS_TYPE = "erofs"
BLOCKSIZE = 4096


def args_parse(argv):
    parser = argparse.ArgumentParser(description='mkeroimage.py')

    parser.add_argument("src_dir", help="The source file for sload.")
    parser.add_argument("device", help="The device for mkfs.")
    parser.add_argument("mount_point", help="The filesystem mountpoint.")
    parser.add_argument("fs_size", help="The size of filesystem.")
    parser.add_argument("--fs_type", help="The filesystem type.")
    parser.add_argument("--dac_config",
                        help="The path of dac config to erofsdroid.")
    parser.add_argument("--inode_size", help="The inode size to mkerofs.")
    parser.add_argument("--file_context",
                        help="The path of file_context to erofsdroid.")
    parser.add_argument("--root_dir", help="The root dir for root image.")
    parser.add_argument("--journal_size", help="The journal_size for mkerofs.")
    parser.add_argument("--reserve_percent",
                        help="The reserve_percent for mkerofs.")
    parser.add_argument("--extend_opts", nargs='+',
                        help="The extend opt for mkerofs.(not support sparse)")
    parser.add_argument("--compress",
                        help="The compressor for mkerofs,"
                             " e.g. lz4 / lz4hc,level=9 / deflate,level=9.")
    parser.add_argument("--physical_cluster",
                        help="The compress physical cluster size in bytes.")
    parser.add_argument("--encrypt", help="The fscrypt support.")

    args = parser.parse_known_args(argv)[0]
    return args


def run_cmd(cmd):
    res = subprocess.Popen(shlex.split(cmd), stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE)
    sout, serr = res.communicate()

    return res.pid, res.returncode, sout, serr


def build_run_mkerofs(args):
    mkerofs_cmd = ""

    def quote_path(path):
        if path and ' ' in path:
            return '"{}"'.format(path)
        return path

    dac_config = quote_path(args.dac_config)
    file_context = quote_path(args.file_context)
    device = quote_path(args.device)
    src_dir = quote_path(args.src_dir)

    mount_point = args.mount_point.strip("/")
    mount_opts = ""
    if mount_point:
        mount_opts = " --mount-point=" + quote_path(mount_point)

    compress_opts = ""
    if args.compress:
        compress_opts += " -z " + quote_path(args.compress)
    if args.physical_cluster:
        compress_opts += " -C " + str(args.physical_cluster)
    if args.extend_opts:
        compress_opts += " -E " + " ".join(args.extend_opts)

    mkerofs_cmd += ("mkfs.erofs -d 7 --fs-config-file=" + dac_config +
                    " --file-contexts=" + file_context +
                    " -b " + str(BLOCKSIZE) + mount_opts + compress_opts +
                    " " + device + " " + src_dir)
    print("info: " + mkerofs_cmd)
    sys.stdout.flush()
    res = run_cmd(mkerofs_cmd)
    print("pid " + str(res[0]) + " ret " + str(res[1]) + "\n" +
          res[2].decode(errors="replace") + res[3].decode(errors="replace"))
    sys.stdout.flush()
    return res[1]


def build(args):
    args = args_parse(args)
    res = build_run_mkerofs(args)
    if res != 0:
        print("error run mkerofs errno: " + str(res))
        sys.exit(1)


if __name__ == '__main__':
    build(sys.argv[1:])
