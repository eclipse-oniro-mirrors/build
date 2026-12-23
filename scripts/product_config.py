#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (c) 2026 Huawei Device Co., Ltd.
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
# http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Read-only product enumeration shared with HB; no Config initialization."""
import json
import os
from pathlib import Path


def read_json(path):
    with open(path, encoding='utf-8') as stream:
        return json.load(stream)


class ProductPaths:
    def __init__(self, root):
        self.root_path = os.path.abspath(root)

    @property
    def vendor_path(self):
        path = os.path.join(self.root_path, 'vendor')
        return path if os.path.isdir(path) else ''

    @property
    def built_in_product_path(self):
        path = os.path.join(self.root_path, 'productdefine/common/products')
        if not os.path.isdir(path):
            raise ValueError('Invalid built-in product path: '+path)
        return path

    @property
    def built_in_product_path_for_llvm(self):
        return os.path.join(self.root_path, 'toolchain/llvm-project/llvm_products')


def _ext_product_path(config, info, p_config_path):
    if info.get('product_path'):
        return os.path.join(config.root_path, info.get('product_path'))
    return p_config_path


def _ext_products(config, scan_path, read_json_func):
    for company in os.listdir(scan_path):
        company_path = os.path.join(scan_path, company)
        if not os.path.isdir(company_path):
            continue
        for product in os.listdir(company_path):
            p_config_path = os.path.join(company_path, product)
            config_path = os.path.join(p_config_path, 'config.json')
            if not os.path.isfile(config_path):
                continue
            info = read_json_func(config_path)
            product_name = info.get('product_name')
            product_path = _ext_product_path(config, info, p_config_path)
            if product_name is None:
                continue
            overlay_path = os.path.join(product_path,
                                        'subsystem_config_overlay.json')
            entry = {
                'company': company,
                "name": product_name,
                'product_config_path': p_config_path,
                'product_path': product_path,
                'version': info.get('version', '3.0'),
                'os_level': info.get('type', "mini"),
                'build_out_path': info.get('build_out_path'),
                'subsystem_config_json': info.get('subsystem_config_json'),
            }
            if os.path.isfile(overlay_path):
                entry['subsystem_config_overlay_json'] = overlay_path
            entry.update({
                'config': config_path,
                'component_type': info.get('component_type', ''),
                'compile_mode': info.get('compile_mode', 'cross'),
            })
            yield entry


def _vendor_products(config, read_json_func):
    for company in os.listdir(config.vendor_path):
        company_path = os.path.join(config.vendor_path, company)
        if not os.path.isdir(company_path):
            continue
        for product in os.listdir(company_path):
            product_path = os.path.join(company_path, product)
            config_path = os.path.join(product_path, 'config.json')
            if not os.path.isfile(config_path):
                continue
            info = read_json_func(config_path)
            product_name = info.get('product_name')
            if product_name is None:
                continue
            yield {
                'company': company,
                "name": product_name,
                'product_config_path': product_path,
                'product_path': product_path,
                'version': info.get('version', '3.0'),
                'os_level': info.get('type', "mini"),
                'config': config_path,
                'component_type': info.get('component_type', ''),
                'compile_mode': info.get('compile_mode', 'cross')
            }


def _built_in_products(directory, read_json_func):
    for item in os.listdir(directory):
        if item[0] in ".":
            continue
        product_name = item[0:-len('.json')
                            ] if item.endswith('.json') else item
        config_path = os.path.join(directory, item)
        info = read_json_func(config_path)
        yield {
            'company': 'built-in',
            "name": product_name,
            'product_config_path': directory,
            'product_path': directory,
            'version': info.get('version', '2.0'),
            'os_level': info.get('type', 'standard'),
            'config': config_path,
            'component_type': info.get('component_type', ''),
            'compile_mode': info.get('compile_mode', 'cross')
        }


def products(config, read_json_func=read_json):
    _ext_scan_path = os.path.join(config.root_path,
                                  'out/products_ext/vendor')
    if os.path.exists(_ext_scan_path):
        yield from _ext_products(config, _ext_scan_path, read_json_func)
    if config.vendor_path != '':
        yield from _vendor_products(config, read_json_func)
    yield from _built_in_products(config.built_in_product_path, read_json_func)
    bipl_path = config.built_in_product_path_for_llvm
    if os.path.isdir(bipl_path):
        yield from _built_in_products(bipl_path, read_json_func)
