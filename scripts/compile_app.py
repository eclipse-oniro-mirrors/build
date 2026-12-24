#!/usr/bin/env python3
# -*- coding: utf-8 -*-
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

import argparse
import os
import sys
import stat
import subprocess
import shutil
import json
import json5
import glob
import uuid
import zipfile
import tempfile
import hashlib
from pathlib import Path

from util import build_utils
from util import file_utils
import hap_dependencies


def parse_args(args):
    parser = argparse.ArgumentParser()
    build_utils.add_depfile_option(parser)

    parser.add_argument('--nodejs', help='nodejs path')
    parser.add_argument('--root-dir', help='root path')
    parser.add_argument('--cwd', help='app project directory')
    parser.add_argument('--sdk-home', help='sdk home')
    parser.add_argument('--hvigor-home', help='hvigor home')
    parser.add_argument('--enable-debug', action='store_true', help='if enable debuggable')
    parser.add_argument('--build-level', default='project', help='module or project')
    parser.add_argument('--assemble-type', default='assembleApp', help='assemble type')
    parser.add_argument('--output-file', help='output file')
    parser.add_argument('--build-profile', help='build profile file')
    parser.add_argument('--system-lib-module-info-list', nargs='+', help='system lib module info list')
    parser.add_argument('--ohos-app-abi', help='ohos app abi')
    parser.add_argument('--ohpm-registry', help='ohpm registry', nargs='?')
    parser.add_argument('--hap-out-dir', help='hap out dir')
    parser.add_argument('--hap-name', help='hap name')
    parser.add_argument('--test-hap', help='build ohosTest if enable', action='store_true')
    parser.add_argument('--test-module', help='specify the module within ohosTest', default='entry')
    parser.add_argument('--module-libs-dir', help='', default='entry')
    parser.add_argument('--sdk-type-name', help='sdk type name', nargs='+', default=['sdk.dir'])
    parser.add_argument('--build-modules', help='build modules', nargs='+', default=[])
    parser.add_argument('--use-hvigor-cache', help='use hvigor cache', action='store_true')
    parser.add_argument('--hvigor-obfuscation', help='hvigor obfuscation', action='store_true')
    parser.add_argument('--ohos-app-enable-asan', help='hvigor enable asan', action='store_true')
    parser.add_argument('--ohos-app-enable-tsan', help='hvigor enable tsan', action='store_true')
    parser.add_argument('--ohos-app-enable-ubsan', help='hvigor enable ubsan', action='store_true')
    parser.add_argument('--strip-rpcid', help='strip rpcid.sc from hap', action='store_true')
    parser.add_argument('--target-out-dir', help='base output dir')
    parser.add_argument('--target-app-dir', help='target output dir')
    parser.add_argument('--ohos-test-coverage', help='enable test coverage when compile hap', action='store_true')
    parser.add_argument('--product', help='set product value of hvigor cmd, default or others')
    parser.add_argument('--host-os', help='host os')
    parser.add_argument('--use-node', help='use node with args', action='store_true')
    parser.add_argument('--use-ats-sdk', help='use ats static sdk (hvigor_static)',
                        action='store_true')
    parser.add_argument('--ohpm-path', help='ohpm path')
    parser.add_argument('--ark-compile-max-size', type=int, default=0,
                        help='max code size (in MB) allowed by ark compiler for ohos app, 0 means not set')
    parser.add_argument('--hvigor-pool-max-size', type=int, default=0,
                        help='max size of hvigor worker pool, 0 means not set')

    options = parser.parse_args(args)
    return options


def get_root_dir():
    current_dir = os.path.dirname(__file__)
    while True:
        check_path = os.path.join(current_dir, ".gn")
        if os.path.exists(check_path):
            return current_dir
        else:
            new_dir = os.path.dirname(current_dir)
            if new_dir == current_dir:
                raise Exception(f"file {__file__} not in ohos source directory")
            else:
                current_dir = new_dir


def make_env(build_profile: str, cwd: str, ohpm_registry: str, options, hash_value: str, node_home: str):
    '''
    Set up the application compilation environment and run "ohpm install"
    :param build_profile: module compilation information file
    :param cwd: app project directory
    :param ohpm_registry: ohpm registry
    :return: None
    '''
    print(f"[{hash_value}] build_profile:{build_profile}; cwd:{cwd}")
    cur_dir = os.getcwd()
    root_dir = get_root_dir()
    ohpm_candidates = [
        os.path.join(root_dir, "prebuilts/hvigorw/5.8.9/ohpm/bin/ohpm"),
        os.path.join(root_dir, "prebuilts/hvigorw/ohpm/bin/ohpm"),
        os.path.join(root_dir, "prebuilts/tool/command-line-tools/ohpm/bin/ohpm"),
    ]
    ohpm_path = next((p for p in ohpm_candidates if os.path.exists(p)), "ohpm")
    if options.ohpm_path:
        ohpm_path = os.path.join(root_dir, options.ohpm_path)
        print(f"[0/0] ohpm path is {ohpm_path}, exists: {os.path.exists(ohpm_path)}")
    with open(build_profile, 'r') as input_f:
        build_info = json5.load(input_f)
        modules_list = build_info.get('modules')
        ohpm_install_cmd = [ohpm_path, 'install']
        if ohpm_registry:
            ohpm_install_cmd.append('--registry=' + ohpm_registry)
        env = {
            'PATH': f"{os.path.dirname(os.path.abspath(node_home))}:{os.environ.get('PATH')}",
            'NODE_HOME': os.path.dirname(os.path.abspath(node_home)),
        }
        os.chdir(cwd)
        if os.path.exists(os.path.join(cwd, 'oh_modules')):
            shutil.rmtree(os.path.join(cwd, 'oh_modules'), ignore_errors=True)
        if os.path.exists(os.path.join(cwd, 'hvigorw')):
            subprocess.run(['chmod', '+x', 'hvigorw'])
        if os.path.exists(os.path.join(cwd, '.arkui-x/android/gradlew')):
            subprocess.run(['chmod', '+x', '.arkui-x/android/gradlew'])
        proc = subprocess.Popen(ohpm_install_cmd,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE,
                                env=env,
                                encoding='utf-8')
        stdout, stderr = proc.communicate()
        if proc.returncode:
            raise Exception('ReturnCode:{}. ohpm install failed. {}'.format(
                proc.returncode, stdout))
    os.chdir(cur_dir)


def get_integrated_project_config(cwd: str, hash_value: str):
    print(f"[0/0] [{hash_value}] project dir: {cwd}")
    with open(os.path.join(cwd, 'hvigor/hvigor-config.json5'), 'r') as input_f:
        hvigor_info = json5.load(input_f)
        model_version = hvigor_info.get('modelVersion')
    return model_version


def get_hvigor_version(cwd: str, hash_value: str):
    print(f"[0/0] [{hash_value}] project dir: {cwd}")
    with open(os.path.join(cwd, 'hvigor/hvigor-config.json5'), 'r') as input_f:
        hvigor_info = json5.load(input_f)
        hvigor_version = hvigor_info.get('hvigorVersion')
    return hvigor_version


def get_unsigned_hap_path(module: str, src_path: str, cwd: str, options, hash_value: str):
    hvigor_version = get_hvigor_version(cwd, hash_value)
    project_name = options.build_profile.replace("/build-profile.json5", "").split("/")[-1]
    model_version = get_integrated_project_config(cwd, hash_value)
    product_value = options.product if options.product else 'default'
    if product_value is None:
        product_value = 'default'
    if options.test_hap:
        if options.target_app_dir and ((hvigor_version and float(hvigor_version[:3]) > 4.1) or model_version):
            new_src_path = os.path.join(options.target_out_dir, options.target_app_dir, project_name, src_path)
            unsigned_hap_path = os.path.join(
                new_src_path, 'build/default/outputs/ohosTest')
        else:
            unsigned_hap_path = os.path.join(
                cwd, src_path, 'build/default/outputs/ohosTest')
    else:
        module_target = get_target_by_module(module, options)
        if options.target_app_dir and ((hvigor_version and float(hvigor_version[:3]) > 4.1) or model_version):
            new_src_path = os.path.join(options.target_out_dir, options.target_app_dir, project_name, src_path)
            unsigned_hap_path = os.path.join(
                new_src_path, f'build/{product_value}/outputs/{module_target}')
        else:
            unsigned_hap_path = os.path.join(
                cwd, src_path, f'build/{product_value}/outputs/{module_target}')
    return unsigned_hap_path


def split_build_modules(build_modules: list):
    new_build_modules = []
    if not build_modules:
        return new_build_modules
    for item in build_modules:
        target = "default"
        module = item
        if "@" in item:
            split_item = item.split("@")
            module = split_item[0]
            target = split_item[1]
        new_build_modules.append({"module": module, "target": target})
    return new_build_modules


def get_target_by_module(module: str, options):
    new_build_modules = split_build_modules(options.build_modules)
    for item in new_build_modules:
        if item["module"] == module:
            return item["target"]
    return "default"


def gen_unsigned_hap_path_json(build_profile: str, cwd: str, options, hash_value: str, write=True):
    '''
    Generate unsigned_hap_path_list
    :param build_profile: module compilation information file
    :param cwd: app project directory
    :return: None
    '''
    unsigned_hap_path_json = {}
    unsigned_hap_path_list = []
    with open(build_profile, 'r') as input_f:
        build_info = json5.load(input_f)
        modules_list = build_info.get('modules')
        for module in modules_list:
            src_path = module.get('srcPath')
            module_name = module.get("name")
            unsigned_hap_path = get_unsigned_hap_path(module_name, src_path, cwd, options, hash_value)
            hap_file = build_utils.find_in_directory(
                unsigned_hap_path, '*-unsigned.hap')
            if hap_file:
                unsigned_hap_path_list.extend(hap_file)
            hsp_file = build_utils.find_in_directory(
                unsigned_hap_path, '*-unsigned.hsp')
            if hsp_file:
                unsigned_hap_path_list.extend(hsp_file)
        unsigned_hap_path_json['unsigned_hap_path_list'] = unsigned_hap_path_list
    if options.depfile and not unsigned_hap_path_list and any(
            task.lower() in ('assembleapp', 'assemblehap', 'assemblehsp')
            for task in options.assemble_type.split(',')):
        raise RuntimeError('Hvigor succeeded but no required unsigned HAP/HSP was generated')
    if write:
        file_utils.write_json_file(options.output_file, unsigned_hap_path_json)
    return unsigned_hap_path_json


def copy_libs(cwd: str, system_lib_module_info_list: list, ohos_app_abi: str, module_libs_dir: str):
    '''
    Obtain the output location of system library .so by reading the module compilation information file,
    and copy it to the app project directory
    :param cwd: app project directory
    :param system_lib_module_info_list: system library module compilation information file
    :param ohos_app_abi: app abi
    :return: None
    '''
    for _lib_info in system_lib_module_info_list:
        lib_info = file_utils.read_json_file(_lib_info)
        lib_path = lib_info.get('source')
        if os.path.exists(lib_path):
            lib_name = os.path.basename(lib_path)
            dest = os.path.join(cwd, f'{module_libs_dir}/libs', ohos_app_abi, lib_name)
            if not os.path.exists(os.path.dirname(dest)):
                os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copyfile(lib_path, dest)


def hvigor_write_log(cmd, cwd, env, hash_value):
    proc = subprocess.Popen(cmd, 
                            cwd=cwd, 
                            env=env,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            encoding='utf-8')
    stdout, stderr = proc.communicate()
    for line in stdout.splitlines():
        print(f"[1/1] [{hash_value}] Hvigor info: {line}")
    for line in stderr.splitlines():
        print(f"[2/2] [{hash_value}] Hvigor warning: {line}")
    os.makedirs(os.path.join(cwd, 'build'), exist_ok=True)
    with os.fdopen(os.open(os.path.join(cwd, 'build', 'build.log'),
                            os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                            stat.S_IWUSR | stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH),
                    'w') as f:
        f.write(f'{stdout}\n')
        f.write(f'{stderr}\n')
    if proc.returncode or "ERROR: BUILD FAILED" in stderr or "ERROR: BUILD FAILED" in stdout:
        raise Exception('ReturnCode:{}. Hvigor build failed: {}'.format(proc.returncode, stderr))
    print(f"[0/0] [{hash_value}] Hvigor build end")


def get_hvigor_home_from_config(options, model_version, config):
    if options.use_node and options.hvigor_home:
        return options.hvigor_home, options.nodejs
    parts = model_version.split('.')
    major_version = parts[0]
    minor_version = parts[1] if len(parts) > 1 else None
    if model_version in config:
        config_hvigor_home = config[model_version].get("hvigor_home")
        config_nodejs_version = config[model_version].get("nodejs_version")
    else:
        if getattr(options, 'use_ats_sdk', False):
            key = f"{major_version}.x.static"
        else:
            key = f"{major_version}.x"
        if key in config:
            specific_config = config[key].get(model_version, {})
            if "hvigor_home" in specific_config:
                config_hvigor_home = specific_config.get("hvigor_home")
                config_nodejs_version = specific_config.get("nodejs_version")
            else:
                config_hvigor_home = config[key].get("default", {}).get("hvigor_home")
                config_nodejs_version = config[key].get("default", {}).get("nodejs_version")
        else:
            config_hvigor_home = None
            config_nodejs_version = None
    if options.use_node:
        return config_hvigor_home, options.nodejs
    return config_hvigor_home, config_nodejs_version


def get_node_path(nodejs_home_config: str, options):
    if nodejs_home_config is None:
        return None
    host_os = options.host_os
    code_home = get_root_dir()
    if host_os == "mac":
        return os.path.join(code_home, f"prebuilts/build-tools/common/nodejs/node-v{nodejs_home_config}-darwin-x64/bin/node")
    elif host_os == "linux" and host_os == "arm64":
        return os.path.join(code_home, f"prebuilts/build-tools/common/nodejs/node-v{nodejs_home_config}-linux-aarch64/bin/node")
    else:
        return os.path.join(code_home, f"prebuilts/build-tools/common/nodejs/node-v{nodejs_home_config}-{host_os}-x64/bin/node")


def get_hvigor_cache_dir(options, cache_base: str) -> str:
    real_cwd = os.path.realpath(options.cwd)
    real_root = os.path.realpath(getattr(options, 'root_dir', None) or get_root_dir())
    if os.path.commonpath([real_root, real_cwd]) == real_root:
        rel_cwd = os.path.relpath(real_cwd, real_root)
    else:
        rel_cwd = uuid.uuid5(uuid.NAMESPACE_URL, real_cwd).hex

    hvigor_cache_dir = os.path.join(cache_base, 'hvigor_cache', rel_cwd)
    if getattr(options, '_sdk_identity', None):
        hvigor_cache_dir = os.path.join(hvigor_cache_dir, options._sdk_identity)
    os.makedirs(hvigor_cache_dir, exist_ok=True)

    return hvigor_cache_dir


def build_hvigor_cmd(cwd: str, model_version: str, options, hash_val: str):
    cmd = ['bash']
    hvigor_version = get_hvigor_version(cwd, hash_val)
    nodejs_home = None
    code_home = get_root_dir()
    with open(os.path.join(code_home, "build/scripts/app_config.json"), 'r') as file:
        config = json.load(file)
    if options.hvigor_home:
        bin_hvigorw = os.path.join(os.path.abspath(options.hvigor_home), 'bin', 'hvigorw')
        root_hvigorw = os.path.join(os.path.abspath(options.hvigor_home), 'hvigorw')
        if os.path.exists(bin_hvigorw):
            cmd.extend([bin_hvigorw])
        elif os.path.exists(root_hvigorw):
            cmd.extend([root_hvigorw])
        else:
            cmd.extend(['hvigorw'])
    elif model_version:
        hvigor_home_config, node_home_config = get_hvigor_home_from_config(options, model_version, config)
        prebuilts_home = os.path.join(code_home, 'prebuilts')
        if hvigor_home_config:
            hvigor_home = os.path.join(os.path.dirname(prebuilts_home), hvigor_home_config)
        else:
            hvigor_home = os.path.join(prebuilts_home, "hvigorw", "5.8.9")
            if not os.path.exists(hvigor_home):
                hvigor_home = os.path.join(prebuilts_home, "hvigorw")
        cmd.extend([f'{hvigor_home}/bin/hvigorw'])

    else:
        cmd.extend(['./hvigorw'])
    
    if options.ohos_app_enable_asan:
        cmd.extend(['-p', 'ohos-debug-asan=true'])
    elif options.ohos_app_enable_tsan:
        cmd.extend(['-p', 'ohos-enable-tsan=true'])
    elif options.ohos_app_enable_ubsan:
        cmd.extend(['-p', 'ohos-enable-ubsan=true'])
    
    product_value = options.product if options.product else 'default'
    if options.test_hap:
        cmd.extend(['--mode', 'module', '-p',
               f'module={options.test_module}@ohosTest', 'assembleHap'])
    elif options.build_modules:
        cmd.extend(options.assemble_type.split(',') + ['--mode',
               'module', '-p', f'product={product_value}', '-p', 'module=' + ','.join(options.build_modules)])
    else:
        cmd.extend(['--mode',
               options.build_level, '-p', f'product={product_value}'] + options.assemble_type.split(','))

    if options.enable_debug:
        cmd.extend(['-p', 'debuggable=true'])
    else:
        cmd.extend(['-p', 'debuggable=false'])

    if options.use_hvigor_cache and os.environ.get('CACHE_BASE'):
        hvigor_cache_dir = get_hvigor_cache_dir(options, os.environ.get('CACHE_BASE'))
        cmd.extend(['-p', f'build-cache-dir={hvigor_cache_dir}'])

    if options.hvigor_obfuscation:
        cmd.extend(['-p', 'buildMode=release'])
    else:
        cmd.extend(['-p', 'hvigor-obfuscation=false'])

    if options.ohos_test_coverage:
        cmd.extend(['-p', 'ohos-test-coverage=true'])
    
    if options.target_app_dir and options.target_app_dir != "":
        if (hvigor_version and float(hvigor_version[:3]) > 4.1) or model_version:
            target_out_dir = os.path.abspath(options.target_out_dir)
            output_dir = os.path.join(target_out_dir, options.target_app_dir)
            cmd.extend(['-c', f'properties.ohos.buildDir="{output_dir}"'])

    if options.ark_compile_max_size:
        cmd.extend(['-c', f'properties.ohos.arkCompile.maxSize={options.ark_compile_max_size}'])

    if options.hvigor_pool_max_size:
        cmd.extend(['-c', f'properties.hvigor.pool.maxSize={options.hvigor_pool_max_size}'])        
        
    cmd.extend(['--no-daemon'])
    if getattr(options, '_sdk_changed', False):
        cmd.append('--no-incremental')
    
    print(f"[0/0] [{hash_val}] hvigor cmd: " + ' '.join(cmd))
    return cmd


def set_sdk_path(cwd: str, model_version: str, options, env, node_home):
    if 'sdk.dir' not in options.sdk_type_name and model_version:
        write_env_sdk(options, env)
    else:
        write_local_properties(cwd, options, node_home)


def write_local_properties(cwd: str, options, node_home: str):
    sdk_dir = options.sdk_home
    nodejs_dir = os.path.abspath(
        os.path.dirname(os.path.dirname(node_home)))
    with os.fdopen(os.open(os.path.join(cwd, 'local.properties'),
                            os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                            stat.S_IWUSR | stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH),
                    'w') as f:
        for sdk_type in options.sdk_type_name:
            f.write(f'{sdk_type}={sdk_dir}\n')
        f.write(f'nodejs.dir={nodejs_dir}\n')


def write_env_sdk(options, env):
    sdk_dir = options.sdk_home
    env['DEVECO_SDK_HOME'] = sdk_dir


def hvigor_sync(cwd: str, model_version: str, env):
    if not model_version:
        subprocess.run(['bash', './hvigorw', '--sync', '--no-daemon'],
                   cwd=cwd,
                   env=env,
                   stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)


def hvigor_build(cwd: str, options, hash_value: str, node_home: str):
    '''
    Run hvigorw to build the app or hap
    :param cwd: app project directory
    :param options: command line parameters
    :return: None
    '''
    model_version = get_integrated_project_config(cwd, hash_value)
    print(f"[0/0] [{hash_value}] model_version: {model_version}")

    cmd = build_hvigor_cmd(cwd, model_version, options, hash_value)

    print(f"[0/0] [{hash_value}] Hvigor clean start")
    env = os.environ.copy()
    env['CI'] = 'true'
    env['PATH'] = f"{os.path.dirname(os.path.abspath(node_home))}:{os.environ.get('PATH')}"
    env['NODE_HOME'] = os.path.dirname(os.path.dirname(os.path.abspath(node_home)))
    find_and_add_ets2panda_lib(options.sdk_home, env)
    set_sdk_path(cwd, model_version, options, env, node_home)

    hvigor_sync(cwd, model_version, env)
    
    print(f"[0/0] [{hash_value}] Hvigor build start")
    hvigor_write_log(cmd, cwd, env, hash_value)
    return cmd


def find_and_add_ets2panda_lib(sdk_home, env):
    ld_lib_path = env.get('LD_LIBRARY_PATH', '')
    # 'ats' is the new layout; 'ets/static' is the legacy layout kept as a
    # fallback until the SDK has fully migrated to the ats package.
    ats_suffix = os.path.join('ats', 'build-tools', 'ets2panda', 'lib')
    ets_suffix = os.path.join('ets', 'static', 'build-tools', 'ets2panda', 'lib')

    ats_in_ld = [path for path in ld_lib_path.split(':') if path.endswith(ats_suffix)]
    ets_in_ld = [path for path in ld_lib_path.split(':') if path.endswith(ets_suffix)]
    if ats_in_ld:
        print(f"[0/0] ets2panda/lib already in LD_LIBRARY_PATH: {ats_in_ld[0]}")
        return True
    elif ets_in_ld:
        print(f"[0/0] ets2panda/lib already in LD_LIBRARY_PATH: {ets_in_ld[0]}")
        return True

    sdk_abs = os.path.abspath(sdk_home)
    ats_dirs = [path for path in glob.glob(os.path.join(sdk_abs, '*', ats_suffix),
                                           recursive=False) if os.path.isdir(path)]
    ets_dirs = [path for path in glob.glob(os.path.join(sdk_abs, '*', ets_suffix),
                                           recursive=False) if os.path.isdir(path)]
    if ats_dirs:
        target_path = ats_dirs[0]
    elif ets_dirs:
        target_path = ets_dirs[0]
    else:
        print("[0/0] ets2panda/lib not found")
        return False

    print(f"[0/0] Find ets2panda/lib dir: {target_path}")
    new_ld_lib_path = f"{ld_lib_path}:{target_path}" if ld_lib_path else target_path
    env['LD_LIBRARY_PATH'] = new_ld_lib_path
    print(f"[0/0] Append {target_path} to LD_LIBRARY_PATH")
    return True


def strip_rpcid_from_haps(build_profile: str, cwd: str, options, hash_value: str):
    if not options.strip_rpcid:
        return

    with open(build_profile, 'r') as f:
        build_info = json5.load(f)

    for module in build_info.get('modules', []):
        src_path = module.get('srcPath')
        module_name = module.get('name')
        unsigned_hap_path = get_unsigned_hap_path(module_name, src_path, cwd, options, hash_value)
        hap_files = build_utils.find_in_directory(unsigned_hap_path, '*-unsigned.hap')
        hsp_files = build_utils.find_in_directory(unsigned_hap_path, '*-unsigned.hsp')
        pkgs = hap_files + hsp_files
        n_pkgs = len(pkgs)
        for i, pkg in enumerate(pkgs):
            print(f'[{i + 1}]/[{n_pkgs}] [{hash_value}] Processing {pkg}...')
            _strip_rpcid_from_pkg(pkg, hash_value)


def _strip_rpcid_from_pkg(raw_pkg_path: str, hash_value: str):
    RPCID = 'rpcid.sc'
    pkg_path = Path(raw_pkg_path)
    orig_mode = stat.S_IMODE(os.stat(pkg_path).st_mode)
    temp_fd, raw_temp_path = tempfile.mkstemp(dir=pkg_path.parent)
    temp_path = Path(raw_temp_path)

    try:
        os.close(temp_fd)
        with zipfile.ZipFile(pkg_path, 'r') as zf_in, zipfile.ZipFile(temp_path, 'w') as zf_out:
            namelist = zf_in.namelist()
            if RPCID not in namelist:
                print(f'[0/0] [{hash_value}] {RPCID} not found in {pkg_path}')
                return

            zf_out.comment = zf_in.comment
            for item in namelist:
                if RPCID == item:
                    print(f'[0/0] [{hash_value}] {RPCID} stripped from {pkg_path}')
                    continue
                info = zf_in.getinfo(item)
                with zf_in.open(info) as src, zf_out.open(info, 'w') as dst:
                    shutil.copyfileobj(src, dst)

        os.chmod(temp_path, orig_mode)
        temp_path.replace(pkg_path)
    except Exception:
        print(f'[0/0] [{hash_value}] Failed to strip {RPCID} from {pkg_path}')
        raise
    finally:
        if temp_path.exists():
            temp_path.unlink()


def main(args):
    options = parse_args(args)
    cwd = os.path.abspath(options.cwd)
    if options.depfile:
        identity = hashlib.sha256(os.path.relpath(cwd, get_root_dir()).encode()).hexdigest()
        with hap_dependencies.lock(Path(get_root_dir())/'out/.hap-locks'/(identity+'.lock')):
            return compile_project(options, cwd)
    return compile_project(options, cwd)


def compile_project(options, cwd):
    hash_result = uuid.uuid4()
    hash_value = str(hash_result).split("-")[0]
    model_version = get_integrated_project_config(cwd, hash_value)
    print(model_version)
    code_home = get_root_dir()
    sdk_state = Path(options.output_file).with_suffix('.sdk-inputs.json')
    if options.depfile:
        with open(options.build_profile) as stream:
            profile = json5.load(stream)
        sdk_location = os.path.relpath(os.path.abspath(options.sdk_home), code_home)
        cache_name = hashlib.sha256(sdk_location.encode()).hexdigest()+'.json'
        sdk_cache = Path(code_home)/'out/.sdk-inputs'/cache_name
        options._sdk_identity, _ = hap_dependencies.sdk_inputs(options.sdk_home, sdk_cache)
        previous = hap_dependencies.read_json(sdk_state)
        options._sdk_changed = (previous.get('identity') != options._sdk_identity
                                or previous.get('sdk') != sdk_location)
    
    if model_version:
        with open(os.path.join(code_home, "build/scripts/app_config.json"), 'r') as file:
            config = json.load(file)
        hvigor_home_config, node_home_config = get_hvigor_home_from_config(options, model_version, config)
        nodejs_home = (
            get_node_path(node_home_config, options)
            if node_home_config and not options.use_node
            else options.nodejs
        )
    else:
        nodejs_home = options.nodejs

    # copy system lib deps to app libs dir
    if options.system_lib_module_info_list:
        copy_libs(cwd, options.system_lib_module_info_list,
                  options.ohos_app_abi, options.module_libs_dir)

    os.environ['PATH'] = '{}:{}'.format(os.path.dirname(
        os.path.abspath(options.nodejs)), os.environ.get('PATH'))

    # add arkui-x to PATH
    os.environ['PATH'] = f'{cwd}/.arkui-x/android:{os.environ.get("PATH")}'

    # generate unsigned_hap_path_list and run ohpm install
    make_env(options.build_profile, cwd, options.ohpm_registry, options, hash_value, nodejs_home)

    # invoke hvigor to build hap or app
    hvigor_command = hvigor_build(cwd, options, hash_value, nodejs_home)

    # strip rpcid.sc from unsigned haps
    strip_rpcid_from_haps(options.build_profile, cwd, options, hash_value)

    # generate a json file to record the path of all unsigned haps, and When signing hap later, 
    # this json file will serve as input to provide path information for each unsigned hap.
    packages = gen_unsigned_hap_path_json(options.build_profile, cwd, options, hash_value,
                                         write=not options.depfile)
    if options.depfile:
        final_identity, final_sdk_paths = hap_dependencies.sdk_inputs(options.sdk_home, sdk_cache)
        if final_identity != options._sdk_identity:
            raise RuntimeError('SDK changed during HAP compilation; refusing to seal stale output')
        inputs = set(hap_dependencies.project_inputs(profile, cwd))
        inputs.update(final_sdk_paths)
        inputs.update(packages['unsigned_hap_path_list'])
        inputs.update([options.build_profile, nodejs_home, __file__, hap_dependencies.__file__,
                       os.path.join(code_home, 'build/scripts/app_config.json')])
        if hvigor_command and len(hvigor_command) > 1:
            inputs.add(os.path.join(cwd, hvigor_command[1]))
        if options.system_lib_module_info_list:
            inputs.update(options.system_lib_module_info_list)
            for name in options.system_lib_module_info_list:
                library = file_utils.read_json_file(name).get('source')
                if library:
                    inputs.add(library)
        build_utils.write_depfile(options.depfile, options.output_file, sorted(inputs), relative_inputs=True)
        hap_dependencies.write_json(sdk_state, {'identity': final_identity, 'sdk': sdk_location})
        # Commit the existing completion output last, and advance it even when
        # recovered HAP names are unchanged. No new empty stamp is introduced.
        hap_dependencies.write_json(options.output_file, packages, force=True)

if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
