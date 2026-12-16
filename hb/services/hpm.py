#!/usr/bin/env python3
# -*- coding: utf-8 -*-

#
# Copyright (c) 2023 Huawei Device Co., Ltd.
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
#

import shutil
import os
import threading
import subprocess
import re
import sys
import json
import tempfile
from enum import Enum

from containers.status import throw_exception
from exceptions.ohos_exception import OHOSException
from services.interface.build_file_generator_interface import BuildFileGeneratorInterface
from util.system_util import SystemUtil
from util.component_util import ComponentUtil
from resources.global_var import CURRENT_OHOS_ROOT, set_hpm_check_info
from resources.global_var import get_hpm_check_info
from util.log_util import LogUtil


class CMDTYPE(Enum):
    BUILD = 1
    INSTALL = 2
    PACKAGE = 3
    PUBLISH = 4
    UPDATE = 5


class Hpm(BuildFileGeneratorInterface):

    def __init__(self):
        super().__init__()

    def run(self):
        self._regist_hpm_path()
        self.execute_hpm_cmd(CMDTYPE.BUILD)

    @throw_exception
    def execute_hpm_cmd(self, cmd_type: int, **kwargs):
        if cmd_type == CMDTYPE.BUILD:
            return self._execute_hpm_build_cmd()
        elif cmd_type == CMDTYPE.INSTALL:
            return self._execute_hpm_install_cmd()
        elif cmd_type == CMDTYPE.PACKAGE:
            return self._execute_hpm_pack_cmd()
        elif cmd_type == CMDTYPE.PUBLISH:
            return self._execute_hpm_publish_cmd()
        elif cmd_type == CMDTYPE.UPDATE:
            return self._execute_hpm_update_cmd()
        else:
            raise OHOSException(
                'You are tring to use an unsupported hpm cmd type "{}"'.format(cmd_type), '3001')

    '''Description: Get hpm excutable path and regist it
    @parameter: none
    @return: Status
    '''

    @throw_exception
    def _check_hpm_version(self, cmd, current_hpm):
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            out, err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        if proc.returncode == 0:
            latest_hpm_version = ""
            pattern = r'^@ohos/hpm-cli\s*\|(?:[^|]*\|){3}([^|]*)'
            for line in out.splitlines():
                match = re.match(pattern, line)
                if match:
                    latest_hpm_version = match.group(1).strip()
                    break
            if latest_hpm_version and latest_hpm_version != current_hpm:
                set_hpm_check_info(
                    "your current hpm version is not the latest, consider update hpm: bash build/prebuilts_config.sh")

    @throw_exception
    def _regist_hpm_path(self):
        hpm_path = shutil.which("hpm")
        if hpm_path and os.path.exists(hpm_path):
            self.exec = hpm_path
        elif os.path.exists(os.path.join(CURRENT_OHOS_ROOT, "prebuilts/hpm/node_modules/.bin/hpm")):
            self.exec = os.path.join(CURRENT_OHOS_ROOT, "prebuilts/hpm/node_modules/.bin/hpm")
        else:
            print("There is no hpm executable file: please execute 'bash build/prebuilts_config.sh' ")
            raise OHOSException(
                'There is no hpm executable file at {}'.format(hpm_path), '0001')

        current_hpm_version = subprocess.run([self.exec, "-V"], capture_output=True, text=True).stdout.strip()
        npm_path = os.path.join(CURRENT_OHOS_ROOT, "prebuilts/build-tools/common/nodejs/current/bin/npm")
        cmd = npm_path + " search hpm-cli --registry https://registry.npmjs.org/"
        cmd = cmd.split()
        thread = threading.Thread(target=self._check_hpm_version, args=(cmd, current_hpm_version))
        thread.start()

    @throw_exception
    def _execute_hpm_build_cmd(self, **kwargs):
        if self._check_skip_download():
            LogUtil.hb_info("Skip download binary dependencies")
            return
        if self.flags_dict.get("local-binarys"):
            self._download_missing_default_deps()
            return
        self._pop_useless_flags()
        LogUtil.hb_info("Tips: If you want to skip download binary dependencies, please use --skip-download")
        hpm_build_cmd = [self.exec, "build"] + self._convert_flags()
        variant = hpm_build_cmd[hpm_build_cmd.index("--variant") + 1]
        logpath = os.path.join('out', variant, 'build.log')
        self._run_hpm_cmd(hpm_build_cmd, log_path=logpath, max_try=3)

    @staticmethod
    def _scan_package_components(package_path: str) -> set:
        components = set()
        if not package_path or not os.path.isdir(package_path):
            return components
        ignore_directories = {'innerapis', 'common', 'binarys'}
        for root, dirs, files in os.walk(package_path):
            dirs[:] = [d for d in dirs if d not in ignore_directories]
            if 'bundle.json' not in files:
                continue
            try:
                with open(os.path.join(root, 'bundle.json'), 'r') as f:
                    bundle_json = json.load(f)
            except Exception:
                continue
            component_name = bundle_json.get('component', {}).get('name')
            if component_name:
                components.add(component_name)
        return components

    def _get_cached_components(self, cache_path: str) -> set:
        components = set()
        deps_file = os.path.join(cache_path, 'dependences.json')
        if not os.path.exists(deps_file):
            return components
        try:
            with open(deps_file, 'r') as f:
                dependences = json.load(f)
        except Exception:
            return components
        for name, info in dependences.items():
            install_path = info.get('installPath', '')
            if not install_path:
                continue
            component_path = os.path.abspath(cache_path + install_path)
            if os.path.exists(os.path.join(component_path, 'bundle.json')):
                components.add(name)
        return components

    def _download_missing_default_deps(self):
        local_binarys = self.flags_dict.get("local-binarys")
        default_deps_path = self.flags_dict.get("defaultDeps")
        if not local_binarys or not default_deps_path or not os.path.exists(default_deps_path):
            LogUtil.hb_info("Skip download binary dependencies")
            return
        try:
            with open(default_deps_path, 'r') as f:
                default_deps = json.load(f)
        except Exception:
            LogUtil.hb_info("Skip download binary dependencies")
            return
        if not isinstance(default_deps, list):
            LogUtil.hb_info("Skip download binary dependencies")
            return
        local_components = self._scan_package_components(local_binarys)
        cache_path = os.path.join(os.path.expanduser("~"), ".hpm", ".hpmcache")
        cached_components = self._get_cached_components(cache_path)
        missing_components = []
        for name in default_deps:
            if name and name not in local_components and name not in cached_components \
                    and name not in missing_components:
                missing_components.append(name)
        if not missing_components:
            LogUtil.hb_info("Skip download binary dependencies")
            return
        LogUtil.hb_info(f"Download missing binary dependencies from remote: {', '.join(missing_components)}")
        temp_file = tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False)
        try:
            json.dump(missing_components, temp_file)
            temp_file.close()
            origin_flags = dict(self.flags_dict)
            try:
                self.flags_dict.pop("local-binarys", None)
                self.flags_dict.pop("skip-download", None)
                self.flags_dict.pop("fast-rebuild", None)
                self.flags_dict["defaultDeps"] = temp_file.name
                self.flags_dict["productComponents"] = temp_file.name
                hpm_build_cmd = [self.exec, "build"] + self._convert_flags()
                variant = self.flags_dict.get("variant", "standard")
                logpath = os.path.join('out', variant, 'build.log')
                self._run_hpm_cmd(hpm_build_cmd, log_path=logpath, max_try=3)
            finally:
                self.flags_dict.clear()
                self.flags_dict.update(origin_flags)
        finally:
            if os.path.exists(temp_file.name):
                os.remove(temp_file.name)

    @throw_exception
    def _execute_hpm_install_cmd(self, **kwargs):
        hpm_install_cmd = [self.exec, "install"] + self._convert_flags()
        self._run_hpm_cmd(hpm_install_cmd)

    @throw_exception
    def _execute_hpm_pack_cmd(self, **kwargs):
        hpm_pack_cmd = [self.exec, "pack", "-t"] + self._convert_flags()
        self._run_hpm_cmd(hpm_pack_cmd)

    @throw_exception
    def _execute_hpm_publish_cmd(self, **kwargs):
        hpm_publish_cmd = [self.exec, "publish", "-t"] + self._convert_flags()
        self._run_hpm_cmd(hpm_publish_cmd)

    @throw_exception
    def _execute_hpm_update_cmd(self, **kwargs):
        hpm_update_cmd = [self.exec, "update"] + self._convert_flags()
        self._run_hpm_cmd(hpm_update_cmd)

    def _run_hpm_cmd(self, cmd, log_path, max_try=1):
        cmd_str = " ".join(cmd)
        SystemUtil.exec_command(
            cmd,
            log_path=log_path,
            pre_msg=f"Executing hpm command: {cmd_str}",
            after_msg="end hpm command",
            custom_line_handle=self._custom_line_handle,
            max_try=max_try
        )
        hpm_info = get_hpm_check_info()
        if hpm_info:
            print(hpm_info)


    def _custom_line_handle(self, line):
        """
        Handle the output line from the hpm command.
        Args:
            line (str): The output line from the hpm command.
        Returns:
            tuple: A tuple containing a boolean indicating whether the line should be processed,
                   and the processed line (or an empty string if the line should be skipped).
        """
        if not hasattr(self, "custom_line_handle_preline"):
            setattr(self, "custom_line_handle_preline", "")

        if line.strip() == "" and "Extracting" in self.custom_line_handle_preline:
            self.custom_line_handle_preline = line
            return False, ""

        if "Extracting..." in line:
            if "Extracted successfully." in line:
                if "DISABLE_PROGRESS" not in os.environ:
                    sys.stdout.write("\r")
                self.custom_line_handle_preline = line
                return True, "Extracted successfully.\n"
            else:
                if "DISABLE_PROGRESS" not in os.environ:
                    sys.stdout.write(f"\r[OHOS INFO]  {line.strip()}")
                self.custom_line_handle_preline = line
                return False, ""
        else:
            self.custom_line_handle_preline = line
            return True, line

    def _convert_args(self) -> list:
        '''
        Description: Convert all registed args into a list
        @parameter: none
        @return: list of all registed args
        '''
        args_list = []

        for key, value in self.args_dict.items():
            if isinstance(value, bool):
                args_list.append('{}={}'.format(key, str(value).lower()))

            elif isinstance(value, str):
                args_list.append('{}="{}"'.format(key, value))

            elif isinstance(value, int):
                args_list.append('{}={}'.format(key, value))

            elif isinstance(value, list):
                args_list.append('{}="{}"'.format(key, "&&".join(value)))

        return args_list

    def _convert_flags(self) -> list:
        '''
        Description: Convert all registed flags into a list
        @parameter: none
        @return: list of all registed flags
        '''
        flags_list = []

        for key, value in self.flags_dict.items():
            # 部件参数无需参数名
            if key == "part_name":
                flags_list.append(str(value))
            else:
                if value == '':
                    flags_list.append('--{}'.format(key))
                elif key == 'path':
                    flags_list.extend(['--{}'.format(key), '{}'.format(str(value))])
                else:
                    flags_list.extend(['--{}'.format(key).lower(), '{}'.format(str(value))])

        if "--buildtype" in flags_list:
            flags_list[flags_list.index("--buildtype")] = "-t"

        return flags_list

    def _check_parts_validity(self, components: list):
        illegal_components = []
        for component in components:
            if not ComponentUtil.search_bundle_file(component):
                illegal_components.append(component)
        if illegal_components:
            raise OHOSException('ERROR argument "--parts": Invalid parts "{}". '.format(illegal_components))

    def _check_skip_download(self):
        if self.flags_dict.get("skip-download"):
            return True
        if self.flags_dict.get("fast-rebuild"):
            return True
        return False
    
    def _pop_useless_flags(self):
        if "skip-download" in self.flags_dict:
            self.flags_dict.pop("skip-download")
        if "fast-rebuild" in self.flags_dict:
            self.flags_dict.pop("fast-rebuild")
        if "local-binarys" in self.flags_dict:
            self.flags_dict.pop("local-binarys")