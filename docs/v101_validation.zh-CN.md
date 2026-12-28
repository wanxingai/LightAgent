# LightAgent v1.0.1 本地验收记录

日期：2026-12-28。候选基线：`8121299` 上的 `develop-v1.0.1` 本地改动。此记录不是发布公告，也不是 GitHub Actions 报告。

## 验收范围

- 从干净的 Git 副本加入候选代码和新增测试。未带入本地示例、日志、`dist/`、未提交的两份旧测试改动或 LightResearch。
- macOS x86_64，使用独立 venv，不继承系统包。Docker daemon 未运行，本次不是 Linux 容器验收。源码目录外以 `python -I` 验证安装包。
- `lightagent-1.0.1-py3-none-any.whl` 的 SHA-256 为 `c341f1befe2aec5e5fe788e3d2594d1111aeb8dfdd934bd3a54989e444e17b0c`。直接构建和从 sdist 重建得到相同文件。两个包均不包含本地测试、dist、LightResearch 或 GitHub 工作流。
- 复测方法见[干净环境与持续负载验收](clean_environment_acceptance.zh-CN.md)。核心测试使用 `tests/acceptance/verify.py`，安装组合使用 `tests/acceptance/installed_profile.py`。

## 安装与兼容性

共 16 个独立安装环境。检查依赖一致性、安装路径与源码一致性、版本和 extras 元数据、对应 SDK 接口、Skills、工具桥和离线模型调用，全部通过。

反向校验：把基础环境声明为 `all` 时正确报告缺少 SDK，把全量环境声明为 `base` 时正确报告可选包残留。四个基础环境只增加 pytest 后，分别通过 18 项可选依赖、Skills、App Server 测试，按条件排除 1 项依赖真实 MCP 的用例；四次安装后的 Job、Subagent、历史恢复冒烟检查均通过。

| 解释器 | 基础包 | `[all]` | 本次 `[all]` 的 MCP / Langfuse |
| --- | --- | --- | --- |
| Python 3.10.16 | 通过 | 通过 | 2.3.0 / 4.18.0 |
| Python 3.11.15 | 通过 | 通过 | 2.4.1 / 5.3.0 |
| Python 3.12.9 | 通过 | 通过 | 2.4.1 / 5.3.0 |
| Python 3.13.14 | 通过 | 通过 | 2.4.1 / 5.3.0 |

Python 3.11 另测 `mcp`、`mem0`、`langfuse`、`litellm`、`oss`、`nos`、`signing` 和 `mcp,mem0`。基础包未安装六个可选 SDK；`[all]` 另含 mem0ai 2.2.1、LiteLLM 1.80.0、boto3 1.45.8 和 cryptography 48.0.1。版本仅代表本次解析，不是新的依赖约束。

核心矩阵首次尝试固定 cryptography 50.0.2，安装器在当前平台的仅二进制模式下未找到可用 wheel。按项目声明的 `>=41,<52` 解析为 48.0.1 后可安装。未修改锁文件；此次未验证完全相同的 Poetry 锁定环境。

Python 3.11 的 MCP 1.12.4、1.30.0、2.3.0 和补测的 2.4.1 各通过 12 项、按筛选条件排除 5 项。范围与常规 CI 一致，未使用生产 MCP 服务。

## 核心回归

第一轮四个版本各为 671 通过、7 跳过、2 排除。之后增加 3 项 Provider 回归，覆盖同名 Provider 的会话隔离、调用超时和主动取消后的资源释放。在四个已安装 wheel 的环境中，这些用例及 UTF-8 日志回归均通过；下文以包含新增测试的整套复测为准，不叠加两轮结果。

独立的 `tests/research/` 目录不参与收集，标记 `requires_lightresearch` 的 2 项测试不执行。7 个跳过项为真实 Codex 1 项、Mem0 Graph 1 项和 Worker/Docker 5 项。Codex 用例另行开启，结果独立记录。

| Python | 通过 | 跳过 | 排除 | 验收器耗时（含安装检查） |
| --- | ---: | ---: | ---: | ---: |
| 3.10.16 | 674 | 7 | 2 | 89.021 秒 |
| 3.11.15 | 674 | 7 | 2 | 75.198 秒 |
| 3.12.9 | 674 | 7 | 2 | 97.844 秒 |
| 3.13.14 | 674 | 7 | 2 | 68.561 秒 |

四份报告均为 `passed`，无失败或错误，均核对了依赖和同一份候选 wheel 的安装。核心回归使用 MCP 1.12.4、Pydantic 2.10.4 和 OpenAI 1.109.1，与按声明解析的可选安装组合分开记录。

## 真实 Codex CLI

使用已登录的 Codex CLI 0.160.0 单独执行 `test_real_codex_workspace_resume_cancel_and_recover`，1 项通过，22.60 秒。核对临时目录内随机标记的读写、恢复后主动取消、再次跨实例恢复时的会话标识和上下文。此结果不覆盖独立的 LightResearch 场景、其他 CLI 版本或真实计费精度。

## 15 分钟持续负载

Python 3.11.7 在隔离源码副本中运行 `tests/acceptance/soak.py`。参数为 `--seconds 900 --concurrency 4 --interval 2 --fault-interval 60 --min-rounds 100`。结果 `status=passed`、`release_gate=true`，实际持续 900.999 秒。

- 447 轮、1,788 个完成任务，15 次独立进程崩溃核对和 15 次 supervisor 重启。幂等键、唯一外部效果、父任务预算、审批防重放、Inbox 及 Job 恢复断言均通过。
- 每批四个任务的延迟 P50 为 0.534 秒，P95 为 0.850 秒，最大 1.939 秒。
- 预热后内存增长 21.133 MiB，低于 128 MiB 上限，结束时活跃线程 1 个。macOS 以进程峰值 RSS 代替即时 RSS，未采集 Linux 文件描述符或容器 OOM 指标。

这是确定性本地后端的单机测试，不涉及真实模型费用，不能据此推断 24 小时生产负载或多机吞吐。通过的是持续负载门槛，不代表所有发布条件已满足。

## 发布前仍需确认

- #100 继续走私密安全报告流程。#39 未配置隔离、固定版本的 Mem0 Graph 实例，未执行真实图后端验收。离线归属检查不替代该项。
- #134、#137、#141、#142、#143 等待作者修订，未纳入候选包。
- 尚未验证 Windows 原生环境、真实 Worker/Docker 集成或本候选提交的远端 CI。发布前需复查未完成的 P0 项及最终候选提交。
