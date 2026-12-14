#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Device Co., Ltd.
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

"""Wrapper for hdi-gen: runs the code generator and writes a stamp file.

Usage: run_hdi_gen.py <hdi-gen-path> [hdi-gen args...] --stamp <stamp-file>
"""

import os
import subprocess
import sys


def main():
    args = sys.argv[1:]
    stamp_file = None
    if "--stamp" in args:
        idx = args.index("--stamp")
        stamp_file = args[idx + 1]
        args = args[:idx] + args[idx + 2:]
    result = subprocess.run(args)
    if result.returncode == 0 and stamp_file is not None:
        with open(stamp_file, "w") as f:
            f.write("done\n")
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
