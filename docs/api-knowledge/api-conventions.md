# build（编译构建框架）API设计与变更约束

新增或修改本模块API前必读。本页是**API层面的模块铁律**；通用编码约束见 `AGENTS.md`（本仓无 knowledge 体系的编码规范文档），不重复。

> 源码基线：`c2bd19d9296f55dd4c51ee4aa472439d3aebda1f` | 生成日期：2026-11-24
> 本页规则必须从当前代码/构建配置中核实得出；社区通用规范仅在与本仓实际一致时引用。

## 命名与风格

- GN模板统一 `ohos_` 前缀（ohos_shared_library、ohos_prebuilt_etc…）；新增模板必须挂入 `ohos.gni` 汇总入口，业务仓只 import `//build/ohos.gni`，禁直接 import 单模板文件。
- 构建参数以 declare_args 声明在 `ohos_var.gni`（全局）、`common.gni`、`version.gni`（版本）或部件自身 gni；参数名用小写下划线；新增前先查重（全局唯一）。
- hb子命令名与参数JSON键（`hb/resources/args/default/*.json`）小写下划线；arg_name 以 `--` 命令行形式暴露。
- 白名单类JSON文件命名保持 `*_whitelist.json` / `*_allow_list.json` 既有惯例。

## 错误码

- 本仓无运行时错误码头文件；对外失败模式为：GN模板 `assert`（gn gen 阶段硬失败）、hb 的 OHOSException（`hb/exceptions/ohos_exception.py`，四位编号）。
- 新增模板校验一律用 assert 携带可定位信息（引用既有断言文案风格，如 "source must be defined for ${target_name}."）；禁止静默忽略非法参数。

## 权限与安全

- 新增编译选项默认值必须满足 `config/security/`、`config/sanitizers/` 基线（安全加固默认开启项不得默认关闭）。
- 敏感信息检测配置 `sensitive_info_config.json` 与编译扫描联动，新增扫描规则须同步该文件。
- 开源合规闭环：引入/升级三方依赖须同步 `third_party_allow_list.json`、Notice（`ohos/notice/`）与 `OAT.xml`。

## 兼容性与版本

- **模板签名冻结**：`ohos_*` 模板的名称、参数名、默认值、语义是全OS公共API，被所有仓 import 消费；改签名=破坏全量构建。新增参数须有默认值且不改变既有目标行为。
- **import顺序冻结**：`ohos.gni` 的 import 顺序与条件分支（support_jsapi、is_arkui_x、is_host_product）是模板注册依赖，禁改。
- **declare_args 冻结**：`ohos_var.gni`/`common.gni`/`version.gni` 既有参数名禁删改；默认值变更须全OS影响评估并请示。
- **子系统与版本注册表**：`subsystem_config.json` 既有映射禁删改；`version.gni` 的 api_version/sdk_version 与发布流程绑定，禁随意改动。
- **hb兼容**：子命令名与既有参数不删不改；参数JSON新增条目不破坏旧命令行。

## syscap与产品适配

- NDK能力声明：ohos_ndk_library 的 system_capability 字段（配 `system_capability_headers`）进入 SDK syscap 清单；min_compact_version 默认取 `version.gni` 的 sdk_version。
- 部件适配范围：bundle.json 的 adapted_system_type（standard/small/mini）；跨系统行为分支用 is_standard_system 等 declare_args。
- 部件特性开关：产品配置经 bundle.json 的 features 段注入部件 gni（条件编译规范见 `docs/bundle.json条件编译配置指导.md`）。

## DFX要求

- 构建可观测：hb 参数 log_level/log_mode/rename_last_log 控制日志；dfx 构建追踪见 `dfx/build_tracker.py`（hb main.py 装饰器）。
- 性能基准：影响构建性能的改动跑 `test/script/start_ex.sh` 的 performance 套；编译性能分析见 `docs/编译性能分析工具使用.md`。

## 变更检查清单

### 新增API（模板/参数/子命令/配置格式）

- [ ] 模板已挂入 `ohos.gni` 且 import 顺序未破坏；参数有默认值
- [ ] 构建参数已在 `ohos_var.gni` 等 declare_args 追加且全局唯一
- [ ] license-sensitive 改动（白名单JSON）已评审
- [ ] `test/script/start_ex.sh` 对应套（template/option）已通过
- [ ] [api-inventory.md] 与 [build-Api.md] 已同步新条目

### 修改API

- [ ] 签名/语义/默认值变化的全OS影响域已核对（消费者视图中的全量import方）
- [ ] 兼容性评估完成（既有仓 BUILD.gn 不需要被迫改写）
- [ ] `test/script/start_ex.sh` template 与 option 套已回归
- [ ] 相关知识条目已更新到新语义

### 删除/废弃API

- [ ] 全OS消费方已确认（无消费或已迁移）；deprecated 说明与替代方案已给出
- [ ] [api-inventory.md] 稳定性边界声明未违反（模板名/参数名/默认值属冻结项，原则上不删）
