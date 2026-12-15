# build（编译构建框架）API场景用法

面向SDD需求开发的场景知识：**需求场景 → API组合 → 用法骨架 → 约束检查点**。每节回答"要做X需求，用哪些API、怎么组合、坑在哪"。场景选取标准：SDD需求开发中反复出现的调用模式（新增模块、声明接口、加测试、依赖引入、调试构建、独立交付）。

> 源码基线：`c2bd19d9296f55dd4c51ee4aa472439d3aebda1f` | 生成日期：2026-11-24
> 单API契约见 [API实体知识](build-Api.md)；新增API规范见 [api-conventions.md](api-conventions.md)。

## 场景：为部件新增一个C++动态库模块并开放跨部件接口

| 子维度 | 内容 |
|---|---|
| 需求描述 | 部件内新增模块源码并构建动态库，同时供其他部件调用。设计时需先确定三件事：模块归属部件（part_name）、是否进镜像（安装参数）、对外接口形态（inner_kits 声明） |
| 涉及API | cxx目标模板族.ohos_shared_library；bundle.json部件声明格式.inner_kits；subsystem_config.json与编译参数体系（subsystem注册） |
| 用法骨架 | 见下方代码块；完整步骤见 `docs/标准系统如何添加一个模块.md` |
| 约束检查点 | part_name 必填且部件已在产品列表；output_dir 禁止显式定义（模板断言）；inner_kits 的 name 必须是真实存在的 GN target；sanitize/use_exceptions 等布尔参数显式声明；license 文件随模块声明 |
| 常见错误 | 只写 sources 不写 part_name → 模块不进镜像、归属回退 build/build_framework；inner_kits 声明了模块但消费方 external_deps 拼写"子系统名:模块名" → 找不到目标（正确为"部件名:模块名"） |

```gn
import("//build/ohos.gni")

ohos_shared_library("myfeature_native") {
  sources = [ "src/myfeature.cpp" ]
  include_dirs = [ "include" ]
  part_name = "myfeature"
  subsystem_name = "my subsystem"   # 或省略，由 part_name 反查
  sanitize = [ "cfi" ]               # 可选安全加固
  install_images = [ "system" ]      # 可选，默认安装镜像
  version_script = "libmyfeature.map"  # 可选，符号导出裁剪
  external_deps = [                  # 跨部件依赖，必须是对方 inner_kits 声明项
    "hilog:libhilog",
  ]
}
```

```json
// bundle.json —— component.build 段
{
  "build": {
    "sub_component": [ "//foundation/myfeature:myfeature" ],
    "inner_kits": [
      {
        "name": "//foundation/myfeature:myfeature_native",
        "header": {
          "header_base": "//foundation/myfeature/include",
          "header_files": [ "myfeature.h" ]
        }
      }
    ],
    "test": [ "//foundation/myfeature/test:tests" ]
  }
}
```

## 场景：为部件添加单元测试目标

| 子维度 | 内容 |
|---|---|
| 需求描述 | 为既有模块补测试并纳入部件 test 目标。需先确定：测试类型（unittest/moduletest/fuzztest…）、module_out_path 命名、是否需要测试资源 |
| 涉及API | 测试模板族.ohos_unittest；测试模板族._ohos_test（module_out_path约束）；bundle.json部件声明格式.build.test |
| 用法骨架 | 见下方代码块；自动链接 googletest（gtest_main+gtest），无需手写 |
| 约束检查点 | module_out_path 必填（断言），惯例"部件名"；测试目标自动 subsystem_name=tests、part_name=unittest，不进产品镜像；rtti 模块需 rtti_compile_flag=true 切 gtest_rtti_main；资源清单用 resource_config_file |
| 常见错误 | 忘写 module_out_path → gn 阶段断言失败；测试目标误加 install_enable 期望进镜像 → 测试产物固定落 out/tests/{test_type} 目录 |

```gn
import("//build/test.gni")

ohos_unittest("myfeature_test") {
  module_out_path = "myfeature"        # 必填
  sources = [ "myfeature_test.cpp" ]
  external_deps = [
    "myfeature:myfeature_native",      # 跨部件（或部件内 deps）
  ]
  resource_config_file = "test/resources.json"  # 可选
}
```

## 场景：跨部件依赖与预置资源引入

| 子维度 | 内容 |
|---|---|
| 需求描述 | 新模块依赖其他部件能力，同时向镜像预置配置文件。需先确定：被依赖模块是否在对方 inner_kits 中（不在则须先推动对方声明）、预置文件目标镜像分区 |
| 涉及API | cxx目标模板族.external_deps；bundle.json部件声明格式.inner_kits；prebuilt模板族.ohos_prebuilt_etc；cxx目标模板族.install_images |
| 用法骨架 | 见下方代码块 |
| 约束检查点 | external_deps 格式严格为"部件名:模块名"；被依赖模块必须是对方 inner_kits 声明项；ohos_prebuilt_etc 的 source 必填且在仓内；改动三方许可相关需同步 `third_party_allow_list.json` |
| 常见错误 | 用 deps 引跨部件模块 → 依赖检查（check_deps）失败；external_deps 引用了对方未在 inner_kits 声明的模块 → 构建报找不到 |

```gn
import("//build/ohos.gni")

ohos_executable("myfeature_daemon") {
  sources = [ "src/main.cpp" ]
  part_name = "myfeature"
  install_enable = true                # 非双框架下默认已为true，显式声明便于阅读
  external_deps = [
    "myfeature:myfeature_native",     # 跨部件：部件名:模块名
    "hilog:libhilog",
  ]
}

ohos_prebuilt_etc("myfeature_cfg") {
  source = "config/myfeature.cfg"     # 必填，仓内路径
  part_name = "myfeature"
  module_install_dir = "etc/myfeature"  # 可选安装子目录
}
```

## 场景：调试构建与单目标编译

| 子维度 | 内容 |
|---|---|
| 需求描述 | 验证BUILD.gn/模板改动或仅编译单个模块，避免全量构建。需先确定：验证深度（仅gn生成/仅load/到ninja）、目标完整label形式 |
| 涉及API | hb构建命令组.参数集；build.sh与build.py入口 |
| 用法骨架 | 见下方命令序列 |
| 约束检查点 | --build-target 不能传子系统名；仅部件名常失败，用完整 `out/{device}/build_configs/{subsystem}/{part}:{part}` 或模块label；--keep-ninja-going 用于调试单目标时保持构建继续；--build-only-gn 验证gn阶段语法 |
| 常见错误 | 把子系统名传给 --build-target → ninja找不到目标；只传部件名短形式 → 重名/歧义；在 `build/` 目录内执行构建（应在源码树根） |

```bash
# 源码树根执行；仅验证 gn 生成
./build.sh --product-name rk3568 --build-only-gn

# 编译单模块（完整label）
./build.sh --product-name rk3568 --build-target foundation/myfeature:myfeature_native

# 调试单目标：出错后继续
./build.sh --product-name rk3568 --build-target foundation/myfeature:myfeature_native --keep-ninja-going

# 传GN参数
./build.sh --product-name rk3568 --gn-args is_debug=true
```

## 场景：部件独立编译与交付闭环

| 子维度 | 内容 |
|---|---|
| 需求描述 | 无完整源码树时验证/交付单个部件（build仓+目标部件仓）。需先确定：部件名、依赖以二进制包下载的可达性（hpm源）、宿主机为 Ubuntu 22.04+ |
| 涉及API | hb构建命令组.indep_build；hb包管理命令组（install/package/publish）；build.sh与build.py入口.环境校验 |
| 用法骨架 | 见下方命令序列；详见 `docs/部件独立编译使用指南.md` 与 `indep_configs/README_zh.md` |
| 约束检查点 | 必须在含 `indep_configs/build_indep.sh` 的目录执行；预下载用 `prebuilts_config.sh` 的 --download-sdk（与 `prebuilts_download.sh` 不同）；白名单约束（`indep_component_whitelist.json`）限定可独立编译部件 |
| 常见错误 | 用 `prebuilts_download.sh` 预下载独立编译依赖 → 方式不对；`-i` 参数位置错误（应为 `hb build {part} -i`） |

```bash
# 环境预下载（独立编译专用）
bash build/prebuilts_config.sh --download-sdk

# 拉取部件依赖（hpm，二进制包到 ~/.hpm）
hb install {part_name}

# 独立编译单部件
hb build {part_name} -i

# 打包与发布
hb package {part_name}
hb publish {part_name}
```

## 场景：构建参数新增与注入

| 子维度 | 内容 |
|---|---|
| 需求描述 | 为产品/部件引入新构建开关。需先确定：参数归属（全局/部件features）、默认值安全性（对全OS影响）、注入方（--gn-args还是产品配置） |
| 涉及API | subsystem_config.json与编译参数体系.declare_args；cxx目标模板族（模板内消费参数）；bundle.json部件声明格式.features |
| 用法骨架 | 见下方代码块；完整规范见 `docs/how-to-add-a-build-parameter.md` |
| 约束检查点 | 参数名全局唯一且不与既有参数重名；不删不改既有参数名与默认值；条件编译用 `docs/bundle.json条件编译配置指导.md` 的 features 机制；变更后跑 `test/script/start_ex.sh` 的 option 套回归 |
| 常见错误 | 改既有参数默认值未评估其他仓隐式依赖 → 全OS构建破坏；新增参数未在产品配置与测试中贯通 → 参数不生效 |

```gn
# ohos_var.gni —— 追加全局参数（declare_args 内）
declare_args() {
  myfeature_enable_boost = false
}
```

```bash
# 注入方式1：命令行
./build.sh --product-name rk3568 --gn-args myfeature_enable_boost=true

# 注入方式2：产品配置 features 段（vendor/{company}/{product}/config.json）
```
