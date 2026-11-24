# build（编译构建框架）API实体知识

按API组组织，每组一张五维表：**接口定义、语义与场景、规格与约束、知识关联、代码与符号**。路径相对仓根；本仓无 knowledge 体系，机制细节参见 `docs/` 编译指导文档与 `AGENTS.md`；本页聚焦"对外契约"。

> 源码基线：`c2bd19d9296f55dd4c51ee4aa472439d3aebda1f` | 生成日期：2026-11-24
> API分组与总览见 [api-inventory.md](api-inventory.md)；本仓API是构建契约（gn模板/命令/配置格式），"签名"对应模板参数表。

## hb构建命令组（hb build / hb indep_build）

### 接口定义

| 子维度 | 内容 |
|---|---|
| 入口与安装 | `hb/main.py`（命令注册表 module_initializers）；pip安装 `hb/setup.py`，包名 ohos-build，Python >= 3.8 |
| 子命令 | build（全量构建）、indep_build（独立编译单部件）、help；`hb build {part_name} -i` 自动转独立编译 |
| 关键参数（54个，JSON注册制） | --product-name（产品名）、--build-target（ninja目标，可重复）、--gn-args、--ninja-args、--ccache（默认True）、--build-type、-f/--full-compilation、--build-only-gn、--build-only-load、--keep-ninja-going、--fast-rebuild、--jobs、--target-cpu、--build-variant、--build-xts、--sbom、--test；独立编译16参数见 `hb/resources/args/default/indepbuildargs.json`（-i、-t、--skip-download、--skip-prebuilts等） |
| 参数注册 | `hb/containers/arg.py` 的 Arg 类读取 `hb/resources/args/default/buildargs.json`；ArgType 含 BOOL/INT/STR/LIST/DICT/SUBPARSERS |

### 语义与场景

| 子维度 | 内容 |
|---|---|
| 接口语义 | 驱动一次完整构建：preloader（产品配置预处理）→ loader（部件装载）→ gn gen → ninja → 打包。`--build-only-gn`/`--build-only-load` 提前停止用于调试；返回值0为成功 |
| 典型调用流程 | 源码树根执行 → 解析参数JSON → resolver按 BuildPhase（PRE_BUILD等阶段）逐个解析 → preloader/loader/gn/ninja service 执行 → 产物落 `out/{device_name}` |
| 前置条件 | 在源码树根执行（`.gn` 软链到 `core/gn/dotfile.gn`）；prebuilts 已由 `prebuilts_download.sh` 下载；独立编译需 Ubuntu 22.04+ 且在含 `indep_configs/build_indep.sh` 的目录执行 |
| 后置状态 | 成功产出镜像到 `out/{device_name}/packages/phone/images/`（产品相关）；失败保留构建日志（log_mode/rename_last_log 参数控制） |

### 规格与约束

| 子维度 | 内容 |
|---|---|
| 权限与授权 | 无系统权限概念；独立编译依赖 hpm（依赖以二进制包下载到 ~/.hpm） |
| 错误码 | `hb/exceptions/ohos_exception.py`（OHOSException，编号如 0018 表示无此子命令）；具体错误见构建日志 |
| 线程与并发 | --jobs 控制 ninja 并行度；ccache/xcache/use_link_cache（lcache）缓存参数影响并发命中 |
| 容量与配额 | Node.js 锁 v14.21.1（`build_scripts/build.sh` 硬校验，不匹配直接退出）；主机 Ubuntu 18.04+（独立编译 22.04+） |
| 稳定性等级 | 子命令名 build/indep_build 冻结；参数JSON新增可演进，已有参数名不删改 |

### 知识关联

| 子维度 | 内容 |
|---|---|
| 上游依赖 | `subsystem_config.json`（preloader读）、各仓 bundle.json（loader读）、`config/BUILDCONFIG.gn`（gn阶段） |
| 下游影响 | 产出全部镜像/SDK/测试报告；测试报告由 `test/` 框架写入构建输出目录下的 test_report |
| 平级关联 | build.sh 与 hb build 等价入口（见 build.sh与build.py入口组）；hb set 预设产品后 build 可省 --product-name |

### 代码与符号

| 子维度 | 内容 |
|---|---|
| 接口定义 | `hb/main.py`、`hb/containers/arg.py`、`hb/resources/args/default/buildargs.json` |
| 实现入口 | `hb/modules/ohos_build_module.py`、`hb/modules/ohos_indep_build_module.py`；服务层 `hb/services/preloader.py`、`hb/services/loader.py`、`hb/services/gn.py`、`hb/services/ninja.py`、`hb/services/indep_build.py` |
| IPC接口码/协议 | 无（进程内CLI） |
| 测试参考 | `hb/test/unitTest/`（unittest，可作参数解析标准用法范例） |

## hb环境命令组（hb set / env / clean）

### 接口定义

| 子维度 | 内容 |
|---|---|
| 入口 | `hb/main.py` 分发到 `hb/modules/ohos_set_module.py`、`hb/modules/ohos_env_module.py`、`hb/modules/ohos_clean_module.py` |
| 子命令与参数 | set：--product-name、--all（产品选择菜单，`hb/services/menu.py`）；env：--sshkey/-s、--dry-clean、--check、--install、--indep-build、--part、--target-cpu、--target-os；clean：--clean-all、--clean-args、--clean-out-product、--clean-ccache |
| 参数注册 | `hb/resources/args/default/setargs.json`（2参数）、`envargs.json`（8参数）、`cleanargs.json`（4参数，CleanPhase 分 REGULAR/DEEP） |

### 语义与场景

| 子维度 | 内容 |
|---|---|
| 接口语义 | set 选择并固化产品配置（写入 `out/` 下 args 文件，后续 build 免 --product-name）；env 配置HPM环境变量与SSH key；clean 清理 out 目录与ccache |
| 典型调用流程 | hb set → 菜单选产品 → hb build（自动带已设产品）；hb clean 清理；hb env --dry-clean 局部清理 |
| 前置条件 | set 需产品配置仓（vendor/{company}/{product}/config.json）存在；env 的 --install 走 hpm 安装 |
| 后置状态 | set 后 `hb/resources/global_var.py` 定义的 CURRENT_*_ARGS 文件被写入；clean 后 out 指定目录删除 |

### 规格与约束

| 子维度 | 内容 |
|---|---|
| 权限与授权 | 无 |
| 错误码 | OHOSException（`hb/exceptions/ohos_exception.py`）；产品不存在时菜单/解析报错 |
| 线程与并发 | 单进程交互式（set 菜单） |
| 容量与配额 | 无 |
| 稳定性等级 | 子命令名与既有参数冻结；参数可追加 |

### 知识关联

| 子维度 | 内容 |
|---|---|
| 上游依赖 | 产品仓 config.json（set）；hpm 工具（env） |
| 下游影响 | set 产物被 build 消费；clean 影响 out/ 与 ccache 缓存命中 |
| 平级关联 | build.sh --product-name 等价于 hb set + hb build 组合 |

### 代码与符号

| 子维度 | 内容 |
|---|---|
| 接口定义 | `hb/containers/arg.py`、`hb/resources/args/default/setargs.json`、`hb/resources/args/default/envargs.json`、`hb/resources/args/default/cleanargs.json` |
| 实现入口 | `hb/modules/ohos_set_module.py`、`hb/modules/ohos_env_module.py`、`hb/modules/ohos_clean_module.py`；`hb/resolver/set_args_resolver.py` 等 |
| IPC接口码/协议 | 无 |
| 测试参考 | `hb/test/unitTest/` |

## hb包管理命令组（hb tool / install / package / publish / update / push）

### 接口定义

| 子维度 | 内容 |
|---|---|
| 入口 | `hb/main.py` 分发到 `hb/modules/` 下 ohos_tool_module.py、ohos_install_module.py、ohos_package_module.py、ohos_publish_module.py、ohos_update_module.py、ohos_push_module.py |
| 子命令与参数 | tool：--ls/--desc/--path/--refs/--format/--clean（目标信息查询）；install：--part/--global/--local/--variant；package：--part/--output；publish：--part；update：--part/--global；push：--part/--sn/--list-targets/--src/--reboot（刷机） |
| 参数注册 | `hb/resources/args/default/` 下 toolargs.json（6）、installargs.json（4）、packageargs.json（2）、publishargs.json（1）、updateargs.json（2）、pushargs.json（5） |

### 语义与场景

| 子维度 | 内容 |
|---|---|
| 接口语义 | 围绕HPM部件包生命周期：install拉取依赖、package打包部件、publish发布、update更新、push经hdc刷机、tool查询构建目标信息 |
| 典型调用流程 | 独立编译场景：hb install {part} 拉依赖 → hb build {part} -i → hb package {part} → hb publish {part}；真机调试：hb push --part {part} --sn {序列号} |
| 前置条件 | hpm/hdc 可用（`hb/services/hpm.py`、`hb/services/hdc.py`）；push 需设备连接 |
| 后置状态 | package 产物落 --output 指定目录；push 后设备重启（--reboot） |

### 规格与约束

| 子维度 | 内容 |
|---|---|
| 权限与授权 | 无 |
| 错误码 | OHOSException；hpm/hdc 原生错误透传 |
| 线程与并发 | 单进程 |
| 容量与配额 | 无 |
| 稳定性等级 | 子命令名冻结；参数可演进 |

### 知识关联

| 子维度 | 内容 |
|---|---|
| 上游依赖 | hpm（部件包管理）、hdc（设备通信） |
| 下游影响 | 独立编译闭环（install→build→package→publish） |
| 平级关联 | `prebuilts_config.sh`（--download-sdk 预下载，属工具链而非部件包） |

### 代码与符号

| 子维度 | 内容 |
|---|---|
| 接口定义 | `hb/resources/args/default/toolargs.json` 等6个JSON |
| 实现入口 | `hb/modules/ohos_tool_module.py` 等6个模块文件；`hb/services/hpm.py`、`hb/services/hdc.py`、`hb/services/prebuilt_sdk.py` |
| IPC接口码/协议 | 无 |
| 测试参考 | `hb/test/unitTest/` |

## build.sh与build.py入口

### 接口定义

| 子维度 | 内容 |
|---|---|
| 入口与目标 | `build_scripts/build.sh`（源码树根软链 build.sh）、`build_scripts/build.py`；shell定位于源码树根（向上查找 `.gn`） |
| 关键参数 | --product-name、--build-target、--gn-args、--ninja-args、--using_hb_new=false（回退旧路径 `scripts/entry.py`）等，最终转交hb build |
| 环境校验 | `build_scripts/build.sh` 校验 bash/系统类型（Darwin直接退出）与 Node v14.21.1 |

### 语义与场景

| 子维度 | 内容 |
|---|---|
| 接口语义 | 官方推荐构建入口：`./build.sh --product-name {product}` 等价 `hb build --product-name {product}`；CI与开发者主入口 |
| 典型调用流程 | 校验shell环境 → 定位源码树根（.gn） → 校验python3/node → 分发 `hb/main.py` build |
| 前置条件 | 源码树根执行；prebuilts python3 存在（缺失硬报错）；Node v14.21.1 |
| 后置状态 | 与 hb build 相同（产物 out/{device_name}） |

### 规格与约束

| 子维度 | 内容 |
|---|---|
| 权限与授权 | 无 |
| 错误码 | shell 阶段 exit 1（环境不符）；后续沿用 hb 错误 |
| 线程与并发 | --jobs 透传 ninja |
| 容量与配额 | Node 版本硬锁 v14.21.1（可复现构建前提） |
| 稳定性等级 | 参数面与 hb build 联动冻结；--using_hb_new 回退开关保留 |

### 知识关联

| 子维度 | 内容 |
|---|---|
| 上游依赖 | `hb/main.py`（新路径）、`scripts/entry.py`（旧路径） |
| 下游影响 | 全部构建产物 |
| 平级关联 | 测试入口 `test/script/start_ex.sh`（pytest框架：option/template/performance/all） |

### 代码与符号

| 子维度 | 内容 |
|---|---|
| 接口定义 | `build_scripts/build.sh`、`build_scripts/build.py` |
| 实现入口 | 同上；旧路径 `scripts/entry.py` |
| IPC接口码/协议 | 无 |
| 测试参考 | `test/script/start_env.sh`、`test/script/start_ex.sh`、`test/example/build_example.json` |

## cxx目标模板族（ohos_executable / ohos_shared_library / ohos_static_library / ohos_source_set / ohos_shared_headers）

### 接口定义

| 子维度 | 内容 |
|---|---|
| 模板文件与导入 | `templates/cxx/cxx.gni`；统一经 `import` `//build/ohos.gni` 引入，禁直接 import 单模板文件 |
| 模板清单 | ohos_executable（可执行）、ohos_shared_library（动态库）、ohos_static_library（静态库）、ohos_source_set（源集）、ohos_shared_headers（头文件组，include_dirs/subsystem_name/part_name 必填，禁 sources） |
| 关键公共参数 | part_name（必选语义：所属部件）、subsystem_name、deps/public_deps/external_deps/public_external_deps、configs/remove_configs、sanitize、use_exceptions、use_rtti、version_script、output_name、output_extension、install_images（executable默认system）、module_install_dir、relative_install_dir、symlink_target_name、install_enable、stack_protector_ret、branch_protector_ret、branch_protector_frt、license_file、license_as_sources、kernel_permission_path、stable、no_default_deps、support_arm64e |
| 特有参数 | ohos_shared_library 独有 innerapi_tags、shlib_type、smo_enable、exported_symbols_list、stl、static_link；ohos_shared_headers 独有 include_dirs |

### 语义与场景

| 子维度 | 内容 |
|---|---|
| 接口语义 | 包装GN原生目标并注入OS约定：部件归属解析、安全编译配置（`config/sanitizers/`）、符号导出控制、Notice收集、module_info生成、安装路径推导 |
| part_name/subsystem_name 推导规则 | 两者都定义直接用；只定义 part_name 时经 `templates/common/get_subsystem_name.py` 查 parts_info/part_subsystem.json 反查子系统；只定义 subsystem_name 时 part_name=subsystem_name；都未定义时回退 build/build_framework |
| 典型调用流程 | BUILD.gn 中 import `//build/ohos.gni` → 声明模板目标（sources/part_name必填）→ gn gen 展开子目标（__collect/__check/__notice/_info等）→ ninja 编译 → 打包安装 |
| 前置条件 | 目标须有 part_name 且部件在产品部件列表中才会进镜像；模块须在部件 bundle.json 的 sub_component（或被其依赖） |
| 后置状态 | 产物落 `out/{subsystem}/{part}`（standard系统）；module_info/notice/依赖检查数据同步生成 |

### 规格与约束

| 子维度 | 内容 |
|---|---|
| 权限与授权 | 无运行时权限概念；kernel_permission_path 参数用于内核权限声明（仅ohos_executable） |
| 安装约束 | ohos_executable 的 install_enable：非双框架（is_double_framework）下**默认true**，双框架强制false，invoker可覆盖；output_dir 禁止显式定义（模板断言） |
| innerapi_tags 约束 | 可取 ndk/llndk/platformsdk/platformsdk_indirect/chipsetsdk/chipsetsdk_indirect/chipsetsdk_sp/chipsetsdk_sp_indirect/passthrough/passthrough_indirect；chipsetsdk 系列四值互斥（断言）；标签决定 auto_relative_install_dir（如 chipsetsdk → chipset_sdk_dir） |
| 线程与并发 | 构建期契约，无运行时语义 |
| 容量与配额 | 无 |
| 稳定性等级 | 模板名、参数签名、默认行为全OS冻结；新增参数须评审并跑 `test/script/start_ex.sh template` 回归 |

### 知识关联

| 子维度 | 内容 |
|---|---|
| 上游依赖 | GN原生目标（executable/shared_library等）、`config/sanitizers/sanitizers.gni`、`config/compiler/`、`ohos/notice/notice.gni` |
| 下游影响 | 打包（module_install_images/relative_install_dir）、依赖检查（check_target）、镜像内容 |
| 平级关联 | prebuilt.gni 提供二进制引入形态；deps 与 external_deps 的部件边界见 bundle.json部件声明格式组 |

### 代码与符号

| 子维度 | 内容 |
|---|---|
| 接口定义 | `templates/cxx/cxx.gni` |
| 实现入口 | 同上（模板即实现）；安全配置 `config/security/`、sanitizer `config/sanitizers/` |
| IPC接口码/协议 | 无 |
| 测试参考 | `test/`（pytest 模板用例）、`test/example/build_example.json`；参考文档 `docs/标准系统如何添加一个模块.md` |

## prebuilt模板族（ohos_prebuilt_*）

### 接口定义

| 子维度 | 内容 |
|---|---|
| 模板文件 | `templates/cxx/prebuilt.gni` |
| 模板清单 | ohos_prebuilt_executable、ohos_prebuilt_shared_library、ohos_prebuilt_static_library、ohos_prebuilt_etc、ohos_prebuilt_rust_library |
| 关键参数 | source（必填，源文件路径）、output、install_enable（etc默认true）、install_images、relative_install_dir、module_install_dir、symlink_path、enable_strip、mini_debug、copy_linkable_file、deps、part_name/subsystem_name、license_file |

### 语义与场景

| 子维度 | 内容 |
|---|---|
| 接口语义 | 把仓内已有二进制/资源文件引入构建并纳入安装打包体系；etc用于配置文件/资源，产物类型标记 etc 并写 deps_data |
| 典型调用流程 | source 指向仓内文件 → 模板执行 ohos_copy → 生成 `{target}_deps_data.json`（label/type/source_path/output_path）→ 打包阶段按 module_info 安装 |
| 前置条件 | source 文件必须在仓内可rebase_path；有 part_name 才进镜像 |
| 后置状态 | 产物与依赖数据落 target_out_dir |

### 规格与约束

| 子维度 | 内容 |
|---|---|
| 权限与授权 | 无 |
| 错误码 | 断言 source 未定义即失败 |
| 线程与并发 | 构建期契约 |
| 容量与配额 | 无 |
| 稳定性等级 | 与cxx模板族同级冻结 |

### 知识关联

| 子维度 | 内容 |
|---|---|
| 上游依赖 | `ohos/copy_files.py`（ohos_copy 内部模板） |
| 下游影响 | 镜像中预置文件布局 |
| 平级关联 | ohos_executable+install_enable 与 prebuilt_executable 的区分：前者源码编译，后者直接引入 |

### 代码与符号

| 子维度 | 内容 |
|---|---|
| 接口定义 | `templates/cxx/prebuilt.gni` |
| 实现入口 | 同上 |
| IPC接口码/协议 | 无 |
| 测试参考 | `test/`；参考 `docs/标准系统如何添加一个模块.md` |

## 测试模板族（ohos_unittest 等）

### 接口定义

| 子维度 | 内容 |
|---|---|
| 模板文件 | `test.gni`（由 `ohos.gni` 汇总引入；测试专用目标经 `import` `//build/test.gni` 或汇总入口） |
| 模板清单（9类） | ohos_unittest、ohos_moduletest、ohos_systemtest、ohos_performancetest、ohos_securitytest、ohos_reliabilitytest、ohos_distributedtest、ohos_fuzztest、ohos_benchmarktest |
| 语言变体 | js：ohos_js_test/ohos_js_unittest/ohos_js_stage_test/ohos_js_stage_unittest；python：ohos_unittest_py 等9类；rust：ohos_rust_unittest/ohos_rust_systemtest；arkts：ohos_arkts_unittest |
| 关键参数 | test_type（_ohos_test必填）、module_out_path（必填，测试输出相对路径）、deps、external_deps、resource_config_file（测试资源清单）、fuzz_config_file（fuzz配置拷贝）、rtti_compile_flag（unittest切换gtest_rtti_main） |

### 语义与场景

| 子维度 | 内容 |
|---|---|
| 接口语义 | 包装 `_ohos_test` 骨架：固定 subsystem_name=tests、part_name={test_type}、ohos_test=true，产物落 `out/tests/{test_type}/{module_out_path}`；并生成 module list 文件（.mlf）供测试框架调度 |
| 典型调用流程 | BUILD.gn 声明 ohos_unittest → 指定 module_out_path（惯例部件名/模块名）→ gn 阶段生成 `{target}.mlf` 与资源拷贝子目标 → 构建产物进 tests 目录 → devatt/xts 调度执行 |
| 前置条件 | module_out_path 必填（断言）；unittest 自动补 googletest 依赖（gtest_main+gtest） |
| 后置状态 | 测试二进制与 resource 配置落 test_output_dir；fuzz 配置落 out/tests/res |

### 规格与约束

| 子维度 | 内容 |
|---|---|
| 权限与授权 | 无 |
| 错误码 | 断言 test_type/module_out_path 缺失即 gn 阶段失败 |
| 线程与并发 | 构建期契约 |
| 容量与配额 | 无 |
| 稳定性等级 | 模板名冻结（xts/测试框架依赖）；参数可追加 |

### 知识关联

| 子维度 | 内容 |
|---|---|
| 上游依赖 | ohos_executable（_ohos_test 内部包装）、googletest 部件、`ohos/testfwk/gen_module_list_files.py` |
| 下游影响 | 部件 bundle.json 的 test 目标列表；XTS/开发者测试调度 |
| 平级关联 | fuzztest 与 unittest 区别：前者生成fuzz配置并链接模糊测试入口 |

### 代码与符号

| 子维度 | 内容 |
|---|---|
| 接口定义 | `test.gni` |
| 实现入口 | 同上；资源拷贝 `ohos/testfwk/testcase_resource_copy.py`；列表生成 `ohos/testfwk/gen_module_list_files.py` |
| IPC接口码/协议 | 无 |
| 测试参考 | `test/`（框架自身用例）；业务侧参考 `docs/编译指导文档.md` |

## rust模板族（ohos_rust_library / ohos_cargo_crate / rust_bindgen / rust_cxx）

### 接口定义

| 子维度 | 内容 |
|---|---|
| 模板文件 | `templates/rust/ohos_rust_library.gni`、`templates/rust/ohos_cargo_crate.gni`、`templates/rust/rust_bindgen.gni`、`templates/rust/rust_cxx.gni`（由 `ohos.gni` 引入，is_arkui_x 分支除外） |
| 模板清单 | ohos_rust_library（rust库）、ohos_cargo_crate（cargo crate 接入）、rust_bindgen（C头生成rust绑定）、rust_cxx（rust/cxx桥接） |
| 关键参数 | part_name/subsystem_name（推导规则同cxx族）、crate_type、configs、features、deps/external_deps、version_script（innerapi符号裁剪） |

### 语义与场景

| 子维度 | 内容 |
|---|---|
| 接口语义 | 把rust代码纳入OS部件化构建：crate 依赖管理、符号表（versionscript）裁剪、与C++互操作桥 |
| 典型调用流程 | ohos_rust_library 声明 → rustc 工具链编译（`rust/rustc_toolchain.gni`）→ 产物 lib{name}.so 进镜像 |
| 前置条件 | rust 工具链在 prebuilts；测试目标依赖 `//build/rust:libstd.dylib.so`（crate_type 存在时自动补） |
| 后置状态 | rust 产物进入部件包 |

### 规格与约束

| 子维度 | 内容 |
|---|---|
| 权限与授权 | 无 |
| 错误码 | 断言与GN原生一致 |
| 线程与并发 | 构建期契约 |
| 容量与配额 | 无 |
| 稳定性等级 | 模板名冻结；rust绑定生成脚本（`templates/rust/rust_bindgen.py`、`templates/rust/rust_cxxbridge.py`）为生成器真源 |

### 知识关联

| 子维度 | 内容 |
|---|---|
| 上游依赖 | `rust/rustc_toolchain.gni`、`templates/rust/rust_template.gni` |
| 下游影响 | rust 测试目标、llndk rust 绑定（innerapi_tags 配合） |
| 平级关联 | build 仓自身 bundle.json 的 inner_kits 声明 `//build/rust:libstd.dylib.so` 等 rust std 桥 |

### 代码与符号

| 子维度 | 内容 |
|---|---|
| 接口定义 | `templates/rust/ohos_rust_library.gni` 等4文件 |
| 实现入口 | 同上；lint 规则 `templates/rust/rust_target_lints.gni` |
| IPC接口码/协议 | 无 |
| 测试参考 | `rust/tests`（//build/rust/tests:tests，bundle.json test 目标） |

## NDK模板族（ohos_ndk_library 等）

### 接口定义

| 子维度 | 内容 |
|---|---|
| 模板文件 | `ohos/ndk/ndk.gni` |
| 模板清单 | ohos_ndk_library、ohos_ndk_copy、ohos_ndk_headers、ohos_ndk_toolchains、ohos_ndk_prebuilt_library、current_ndk、ohos_ndk_lite_library |
| 关键参数 | ndk_description_file（必填，NDK能力描述JSON）、system_capability、system_capability_headers、min_compact_version（默认取 sdk_version）、output_name、output_extension（默认 z.so）、deps |

### 语义与场景

| 子维度 | 内容 |
|---|---|
| 接口语义 | 生成NDK（面向三方应用的C接口库）：按描述文件生成stub C文件（`ohos/ndk/generate_ndk_stub_file.py`）、build_config 元数据、syscap 声明 |
| 典型调用流程 | 提供 ndk_description_file（声明头文件/符号）→ 模板生成 .c stub 与 `{target}.build_config` → SDK打包阶段收集 ndk_config metadata |
| 前置条件 | sdk 相关 declare_args（`ohos_var.gni` 中 sdk_build_public 等）；版本取 `ohos/version.py` 解析 sdk_version |
| 后置状态 | NDK产物进入 SDK 目录结构（ndk_dir） |

### 规格与约束

| 子维度 | 内容 |
|---|---|
| 权限与授权 | 无 |
| 错误码 | 断言 ndk_description_file 必填 |
| 线程与并发 | 构建期契约 |
| 容量与配额 | min_compact_version 断言非0 |
| 稳定性等级 | NDK面向三方应用，符号面受API评审冻结约束；描述文件格式变更需SDK评审 |

### 知识关联

| 子维度 | 内容 |
|---|---|
| 上游依赖 | `ohos/version.py`（版本）、`config/components/sdk/` |
| 下游影响 | SDK/NDK 发布产物与 syscap 清单 |
| 平级关联 | cxx模板族的 innerapi_tags 含 ndk 标签时与NDK发布联动 |

### 代码与符号

| 子维度 | 内容 |
|---|---|
| 接口定义 | `ohos/ndk/ndk.gni` |
| 实现入口 | `ohos/ndk/generate_ndk_stub_file.py` |
| IPC接口码/协议 | 无 |
| 测试参考 | `docs/how-to-use-the-ndk-tools.md`、`docs/how-to-build-linux-arm64-sdk.md` |

## 应用与HAP模板族（ohos_app / ohos_hap）

### 接口定义

| 子维度 | 内容 |
|---|---|
| 模板文件 | `ohos/app/app.gni`、`ohos/ace/ace.gni`（由 `ohos.gni` 的 support_jsapi 条件分支引入） |
| 模板清单 | ohos_app、ohos_hap、ohos_app_scope、ohos_assets、ohos_js_assets、ohos_resources、js_declaration、gen_js_obj |
| 关键参数（ohos_hap） | hap_profile（必填）、hap_name、final_hap_path、js2abc（默认 build_ark）、ets2abc、js_build_mode（默认 release）、deps、subsystem_name/part_name、install_enable、module_install_dir |

### 语义与场景

| 子维度 | 内容 |
|---|---|
| 接口语义 | 构建HAP应用包：JS/ETS资源编译（方舟编译链 abc）、profile校验、hap打包 |
| 典型调用流程 | hap_profile 声明 → js/js_assets/resources 收集 → ets2abc/js2abc 字节码化 → 打包 .hap |
| 前置条件 | support_jsapi=true（产品配置）；ACE工具链就绪 |
| 后置状态 | .hap 产物落 target_out_dir 或 final_hap_path |

### 规格与约束

| 子维度 | 内容 |
|---|---|
| 权限与授权 | 无 |
| 错误码 | 断言 hap_profile 必填 |
| 线程与并发 | 构建期契约 |
| 容量与配额 | 无 |
| 稳定性等级 | 模板名冻结；应用构建行为与DevEco/hvigor生态联动 |

### 知识关联

| 子维度 | 内容 |
|---|---|
| 上游依赖 | ACE工具链、ark字节码工具（templates/abc） |
| 下游影响 | 预置应用进镜像（install_images） |
| 平级关联 | `scripts/check_hvigor_hap.py`（hvigor构建检查） |

### 代码与符号

| 子维度 | 内容 |
|---|---|
| 接口定义 | `ohos/app/app.gni`、`ohos/ace/ace.gni` |
| 实现入口 | 同上 |
| IPC接口码/协议 | 无 |
| 测试参考 | `docs/how-to-build-a-hap.md`、`docs/how-to-build-a-app.md` |

## SA profile与Notice模板（ohos_sa_profile / collect_notice / ohos_group / ohos_idl / ohos_bpf）

### 接口定义

| 子维度 | 内容 |
|---|---|
| 模板文件 | `ohos/sa_profile/sa_profile.gni`、`ohos/notice/notice.gni`、`templates/common/ohos_templates.gni`、`templates/idl/ohos_idl.gni`、`templates/bpf/ohos_bpf.gni` |
| 模板清单 | ohos_sa_profile、ohos_sa_install_info、ohos_sa_info_archive、collect_notice、ohos_group、ohos_idl、ohos_bpf |
| 关键参数 | ohos_sa_profile：sources（必填，SA profile JSON）、part_name 或 subsystem_name；collect_notice：license_file、license_as_sources、module_name、module_source_dir |

### 语义与场景

| 子维度 | 内容 |
|---|---|
| 接口语义 | ohos_sa_profile 收集SA配置JSON并生成 `{target}_info.json` 与 sa_install_info metadata（供safwk装载）；collect_notice 为每个模块收集开源License生成 notice.txt；ohos_group 是部件分组聚合点 |
| 典型调用流程 | SA仓声明 ohos_sa_profile → sa_profile.py 解析 profile → 输出 sa_profile/inputs/{part} 安装信息 → 打包进镜像；cxx模板族自动为非test目标挂 notice 子目标 |
| 前置条件 | SA profile 格式与 samgr/safwk 契约一致（sa_profile JSON） |
| 后置状态 | SA配置进镜像供 safwk 启动装载；Notice 汇总为镜像级开源声明 |

### 规格与约束

| 子维度 | 内容 |
|---|---|
| 权限与授权 | 无 |
| 错误码 | 断言 sources / part_name 缺失失败 |
| 线程与并发 | 构建期契约 |
| 容量与配额 | 无 |
| 稳定性等级 | 模板名冻结；sa profile JSON格式是跨仓契约（samgr/safwk 侧消费） |

### 知识关联

| 子维度 | 内容 |
|---|---|
| 上游依赖 | `ohos/sa_profile/sa_profile.py` |
| 下游影响 | 镜像SA注册表、开源合规（OAT.xml 与 `ohos/sbom/`） |
| 平级关联 | hisysevent 声明收集在 `ohos/hisysevent/`（配套合规面） |

### 代码与符号

| 子维度 | 内容 |
|---|---|
| 接口定义 | `ohos/sa_profile/sa_profile.gni`、`ohos/notice/notice.gni`、`templates/common/ohos_templates.gni`、`templates/idl/ohos_idl.gni`、`templates/bpf/ohos_bpf.gni` |
| 实现入口 | `ohos/sa_profile/sa_profile.py`；notice 见 `ohos/notice/` |
| IPC接口码/协议 | 无（sa profile JSON格式属应用层协议，定义在 samgr 侧） |
| 测试参考 | `docs/开源软件Notice收集策略说明.md`、`docs/生成开源软件包.md` |

## bundle.json部件声明格式（component 段）

### 接口定义

| 子维度 | 内容 |
|---|---|
| 声明文件 | 各部件仓根 `bundle.json`；本仓自身样例 `bundle.json`（component.name=build_framework） |
| component 字段 | name（部件名）、description、subsystem（所属子系统，注册于 `subsystem_config.json`）、adapted_system_type（standard/small/mini）、rom、ram、features（部件特性开关，供产品配置注入）、deps（部件间依赖声明）、build |
| build 字段 | sub_component（构建入口 GN target 列表）、inner_kits（跨部件对外接口声明列表）、test（测试目标列表） |
| inner_kits 条目 | name（GN target，如 `//build/rust:libstd.dylib.so`）、header：{header_base, header_files} |

### 语义与场景

| 子维度 | 内容 |
|---|---|
| 接口语义 | 部件元数据真源：loader 按部件收集 sub_component 构建入口；inner_kits 是**对外能力承诺**，跨部件 external_deps 只能引用被依赖部件 inner_kits 中声明的模块 |
| 典型调用流程 | 新增部件：仓根建 bundle.json → 声明 component.build.sub_component → 在 `subsystem_config.json` 确认子系统 → 产品 config.json 勾选部件 |
| 前置条件 | subsystem 必须已在 `subsystem_config.json` 注册；features 键名被产品配置引用时须匹配 |
| 后置状态 | hb loader 生成部件信息进 `out/{device}/build_configs/`；依赖检查按 deps 声明核对 |

### 规格与约束

| 子维度 | 内容 |
|---|---|
| 权限与授权 | 无 |
| 错误码 | 未注册子系统/部件不在产品列表 → 构建报错（loader阶段） |
| 线程与并发 | 构建期契约 |
| 容量与配额 | 无 |
| 稳定性等级 | 格式字段冻结；inner_kits 增删属对外契约变更需评审 |

### 知识关联

| 子维度 | 内容 |
|---|---|
| 上游依赖 | `subsystem_config.json`、产品仓 config.json |
| 下游影响 | external_deps 可用集、部件独立编译（hb indep_build）的边界 |
| 平级关联 | deps/external_deps 语义：部件内用 deps，跨部件用 external_deps，格式"部件名:模块名"（见 `docs/关于deps及external_deps的使用.md`） |

### 代码与符号

| 子维度 | 内容 |
|---|---|
| 接口定义 | `bundle.json`（本仓样例）、格式消费方 `hb/services/loader.py` |
| 实现入口 | `hb/services/loader.py`、`hb/services/preloader.py` |
| IPC接口码/协议 | 无 |
| 测试参考 | `docs/bundle.json条件编译配置指导.md`、`docs/部件化编译最佳实践.md` |

## subsystem_config.json与编译参数体系（declare_args）

### 接口定义

| 子维度 | 内容 |
|---|---|
| 注册表 | `subsystem_config.json`：{path, name} 键值映射（如 arkui → foundation/arkui）；新增子系统在此追加 |
| 参数声明 | `ohos_var.gni`（核心：is_large_system、sdk系列、镜像分区目录 system_base_dir/ramdisk_base_dir/vendor_base_dir 等）、`common.gni`（build_variant、build_framework_compiler_optimize_level 等）、`version.gni`（sdk_version="26.0.1.46"、api_version="26"、release_type、platform_version） |
| 注入方式 | hb build --gn-args key=value；产品配置 features 注入部件级参数 |

### 语义与场景

| 子维度 | 内容 |
|---|---|
| 接口语义 | declare_args 声明的GN参数是全OS可注入的构建开关；子系统注册表决定 loader 能否找到部件仓 |
| 典型调用流程 | 新增构建参数：在 `ohos_var.gni` 等 declare_args 追加 → hb build --gn-args 使用 → 产品/部件配置固化默认值 |
| 前置条件 | 参数名全局唯一；改默认值须评估全OS隐式依赖 |
| 后置状态 | 参数进入 gn gen 环境，模板/配置按值分支 |

### 规格与约束

| 子维度 | 内容 |
|---|---|
| 权限与授权 | 无 |
| 错误码 | 未知参数/未注册子系统在 gn gen 或 loader 阶段报错 |
| 线程与并发 | 构建期契约 |
| 容量与配额 | 无 |
| 稳定性等级 | 已有参数名与默认值冻结（全OS隐式依赖）；`version.gni` 版本号与发布流程绑定 |

### 知识关联

| 子维度 | 内容 |
|---|---|
| 上游依赖 | GN declare_args 机制、产品配置（vendor/*/config.json） |
| 下游影响 | 模板行为分支（is_double_framework、build_xts等）、SDK/NDK版本产物 |
| 平级关联 | 编译选项白名单见"白名单与编译选项配置"组 |

### 代码与符号

| 子维度 | 内容 |
|---|---|
| 接口定义 | `subsystem_config.json`、`subsystem_config_example.json`、`ohos_var.gni`、`common.gni`、`version.gni` |
| 实现入口 | hb侧 `hb/services/preloader.py`；GN侧 `config/BUILDCONFIG.gn` |
| IPC接口码/协议 | 无 |
| 测试参考 | `docs/how-to-add-a-build-parameter.md`、`docs/编译选项规范.md`、`test/script/start_ex.sh` 的 option 套 |

## 白名单与编译选项配置

### 接口定义

| 子维度 | 内容 |
|---|---|
| 白名单文件 | `compile_env_allowlist.json`（环境变量白名单）、`compile_standard_whitelist.json`、`third_party_allow_list.json`（三方依赖许可）、`auto_install_whitelist.json`、`component_compilation_whitelist.json`、`component_feature_whitelist.json`、`subsystem_components_whitelist.json`、`indep_component_whitelist.json`、`system_arm64e_whitelist.json`、`sensitive_info_config.json` |
| 编译选项基线 | `config/compiler/`、`config/clang/`、`config/sanitizers/`（模板默认注入的编译/安全选项） |

### 语义与场景

| 子维度 | 内容 |
|---|---|
| 接口语义 | license-sensitive 合规约束：哪些环境变量/三方库/部件特性/安装目标被允许；编译扫描按白名单裁决 |
| 典型调用流程 | 引入三方依赖 → 更新 `third_party_allow_list.json` → 同步 Notice/OAT（`OAT.xml`）→ 编译扫描通过 |
| 前置条件 | 变更属"改动前必须请示"项（license-sensitive） |
| 后置状态 | 扫描结果写入构建日志 |

### 规格与约束

| 子维度 | 内容 |
|---|---|
| 权限与授权 | 无 |
| 错误码 | 不在白名单的环境变量/依赖在扫描阶段报错 |
| 线程与并发 | 构建期契约 |
| 容量与配额 | 无 |
| 稳定性等级 | 变更需评审；与开源合规闭环绑定 |

### 知识关联

| 子维度 | 内容 |
|---|---|
| 上游依赖 | `templates/common/check_build_target.py`、`templates/common/check_deps_handler.py` 等扫描脚本 |
| 下游影响 | 编译扫描（`docs/编译扫描说明.md`）、SBOM（`ohos/sbom/`） |
| 平级关联 | `sensitive_info_config.json` 约束敏感信息检测 |

### 代码与符号

| 子维度 | 内容 |
|---|---|
| 接口定义 | 上述白名单JSON文件（仓根） |
| 实现入口 | `templates/common/` 扫描脚本、`tools/check_deps` |
| IPC接口码/协议 | 无 |
| 测试参考 | `docs/编译扫描说明.md`、`docs/编译选项规范.md` |
