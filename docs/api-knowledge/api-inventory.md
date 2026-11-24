# build（编译构建框架）API清单

本模块全部对外API面的盘点。本仓API面是**构建契约**而非传统头文件：2类API面（A7 CLI工具、A8配置声明格式），共14组；被全 OS 所有业务仓消费。

> 源码基线：`c2bd19d9296f55dd4c51ee4aa472439d3aebda1f` | 生成日期：2026-11-24
> 每组的契约详情见 [API实体知识](build-Api.md)；本页只回答"有什么、给谁用、多稳定"。

## API分类总览

| API类别 | 覆盖内容（目录/头文件） | 主要消费者 | 稳定性 | 详细条目 |
|---|---|---|---|---|
| CLI / 工具 | `hb/`、`build_scripts/build.sh`、`build_scripts/build.py` | 全体OS开发者/CI | 模板名与子命令名冻结，参数可演进 | hb构建命令组、hb环境命令组、hb包管理命令组、build.sh与build.py入口 |
| 配置声明格式 | `templates/`、`ohos/`、`bundle.json`格式、`subsystem_config.json`、`ohos_var.gni`、白名单JSON | 全体业务仓BUILD.gn编写者 | 模板名/参数签名/默认值冻结（全OS公共API） | cxx目标模板族、prebuilt模板族、测试模板族、rust模板族、NDK模板族、应用与HAP模板族、SA profile与Notice模板、bundle.json部件声明格式、subsystem_config.json与编译参数体系、白名单与编译选项配置 |

## 各API面明细

### 1. CLI / 工具

| 工具 | 入口 | 子命令/用法 | 说明 | 条目 |
|---|---|---|---|---|
| hb | `hb/main.py`（pip安装名 ohos-build） | build、indep_build、set、env、clean、tool、install、package、publish、update、push、help | 构建流程：preloader → loader → gn gen → ninja → 打包 | hb构建命令组、hb环境命令组、hb包管理命令组 |
| build.sh | `build_scripts/build.sh`（源码树根软链） | ./build.sh --product-name {product} | 分发到 `hb/main.py` 的 build 子命令 | build.sh与build.py入口 |
| build.py | `build_scripts/build.py` | python3 build.py | 旧入口路径，`--using_hb_new=false` 时走 `scripts/entry.py` | build.sh与build.py入口 |

### 2. 配置声明格式

| 格式 | 典型文件位置 | 声明对象 | 解析方 | 条目 |
|---|---|---|---|---|
| GN模板（cxx） | `templates/cxx/cxx.gni` | C/C++目标（可执行/动态库/静态库/源集/头文件组） | GN | cxx目标模板族 |
| GN模板（prebuilt） | `templates/cxx/prebuilt.gni` | 预编译产物引入 | GN | prebuilt模板族 |
| GN模板（test） | `test.gni` | 测试目标（unittest/fuzztest等9类及变体） | GN | 测试模板族 |
| GN模板（rust） | `templates/rust/ohos_rust_library.gni` 等 | Rust目标 | GN | rust模板族 |
| GN模板（ndk） | `ohos/ndk/ndk.gni` | NDK库与头文件集 | GN | NDK模板族 |
| GN模板（app/ace） | `ohos/app/app.gni`、`ohos/ace/ace.gni` | HAP应用目标 | GN | 应用与HAP模板族 |
| GN模板（sa_profile/notice） | `ohos/sa_profile/sa_profile.gni`、`ohos/notice/notice.gni`、`templates/common/ohos_templates.gni`、`templates/idl/ohos_idl.gni`、`templates/bpf/ohos_bpf.gni` | SA配置/开源Notice/分组/IDL/BPF | GN | SA profile与Notice模板 |
| 部件声明JSON | 各仓 `bundle.json` 的 component 段 | 部件元数据与构建入口、inner_kits、测试 | hb loader与GN | bundle.json部件声明格式 |
| 子系统注册JSON | `subsystem_config.json` | 子系统名到路径映射 | hb preloader | subsystem_config.json与编译参数体系 |
| GN参数声明 | `ohos_var.gni`、`common.gni`、`version.gni` | declare_args 编译参数与版本 | GN | subsystem_config.json与编译参数体系 |
| 白名单JSON | `compile_env_allowlist.json`、`compile_standard_whitelist.json`、`third_party_allow_list.json`、`auto_install_whitelist.json`、`component_compilation_whitelist.json`、`component_feature_whitelist.json`、`subsystem_components_whitelist.json`、`sensitive_info_config.json` | 编译合规约束 | 构建扫描检查 | 白名单与编译选项配置 |

## 豁免与限缩说明

以下目录经盘点不作为通用API面条目展开，理由如下：

| 路径 | 理由 |
|---|---|
| `templates/abc/`、`templates/cangjie/`、`templates/kernel/`、`templates/metadata/`、`templates/update/` | 面向特定子系统（方舟字节码、仓颉、内核、元数据、升级包）的专用模板，非全OS通用面；改动时按模板族对应模式评审 |
| `lite/` | 小型/轻量系统独立构建框架，自带模板体系，不属标准系统API面 |
| `toolchain/`、`rust/` | 工具链定义与Rust工具链支撑，被 `config/` 与模板内部消费 |
| `core/gn/`、`core/build_scripts/` | GN生成内部逻辑（dotfile.gn），无对外模板签名 |
| `ohos/images/`、`ohos/packages/`、`ohos/sbom/`、`ohos/sdk/` | 镜像打包、SBOM、SDK生成的内部实现，经 bundle.json test 与 hb 参数间接暴露 |
| `indep_configs/` | 独立编译配套，经 hb indep_build 命令暴露（见 hb构建命令组） |
| `test/` | 构建框架自身测试（pytest），见 build.sh与build.py入口的测试参考 |

## 消费者视图

| API面 | 已知主要消费方 | 跨仓同步点（如有） |
|---|---|---|
| ohos.gni 与全部 ohos_* 模板 | 全 OS 业务仓 BUILD.gn（import `//build/ohos.gni`） | 模板名/参数签名/默认值变更影响全量构建，须全仓同步评审 |
| bundle.json component 格式 | 全体部件仓 + hb loader（`hb/services/loader.py`） | inner_kits 名称与头文件清单是对外契约 |
| `subsystem_config.json` | hb preloader、各部件 bundle.json 的 subsystem 字段 | 子系统名注册表，新增子系统须改本仓此文件 |
| `version.gni` | SDK/NDK生成（`ohos/ndk/ndk.gni` 调用 `ohos/version.py`）、发布流程 | sdk_version/api_version 与发布绑定 |
| hb 命令 | 开发者、CI、`build_scripts/build.sh` | 子命令名与参数文件（`hb/resources/args/default/*.json`）演进需保持兼容 |
| declare_args 参数（`ohos_var.gni` 等） | 全体仓 --gn-args 与产品配置 | 参数名与默认值被隐式依赖，禁删改名 |

## 稳定性与变更边界

- **冻结（全OS公共API，改动须请示）**：`ohos_*` 模板名称、参数签名、默认行为；`ohos.gni` import顺序与条件分支；`ohos_var.gni`/`common.gni`/`version.gni` 已有 declare_args 参数名与默认值；`subsystem_config.json` 既有映射；`version.gni` 版本号。
- **需跨仓同步**：部件 inner_kits 声明变化（头文件清单）、子系统新增（`subsystem_config.json` + 产品配置）、白名单类 JSON（license-sensitive，见 `sensitive_info_config.json` 与各 `*_whitelist.json`）。
- **可演进**：hb 子命令的参数集合（JSON注册制，新增不破坏旧用法）、`hb/services/` 内部实现、构建性能优化（ccache/预编译头等）。
