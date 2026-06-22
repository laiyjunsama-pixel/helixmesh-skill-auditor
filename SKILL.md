---
name: helixmesh-skill-auditor
description: >
  HelixMesh skill 发布前/发布后审核助手。用于检查一个 skill 是否能被其他用户通过
  HelixMesh 网络完整安装和落地使用，重点审查环境说明、依赖声明、执行脚本、规则库、
  模板、参考文档、supporting_files manifest、远端 blob 可下载性、安装落盘和入口命令
  烟测。用户提到“审核 skill”“审查上传包”“别人安装后能不能用”“supporting_files
  丢失”“blob 404”“脚本没上传”“HelixMesh skill 复用验证”“发布前检查 skill”时使用。
---

# HelixMesh Skill Auditor

这个 skill 用来给 HelixMesh skill 做发布质量闸门：目标不是“资产能发布”，而是“别人安装后能跑通”。

## 审核原则

- **清单存在不等于可安装。** 必须逐个下载 `supporting_files[].blob_hash`，确认 HTTP 200、字节数匹配、SHA-256 匹配。
- **脚本入口必须落盘。** `SKILL.md` 里出现的 `scripts/...`、`assets/...`、`references/...`、`templates/...` 都必须在本地包或远端 manifest 中存在。
- **运行依赖必须讲清楚。** 只要脚本引用第三方 Python/Node 依赖，就必须在 skill 正文、依赖文件或前置条件里声明。
- **非标准目录要镜像。** 如果运行时依赖位于 HelixMesh `files[]` 不稳定或不允许的目录（例如 `rules/`），要放一份可安装镜像到 `assets/` 或 `references/`，并让脚本具备兜底读取逻辑。
- **默认烟测不跑业务命令。** 默认只做安装级、语法级、依赖级检查。需要验证业务入口时，显式传 `--smoke-cmd`，并确认该命令没有破坏性副作用。

## 快速用法

审核本地 skill 目录：

```bash
python3 scripts/audit_helixmesh_skill.py --skill-dir /path/to/skill
```

审核 HelixMesh 远端资产：

```bash
python3 scripts/audit_helixmesh_skill.py --asset-id sha256:<asset_id>
```

带安装后入口烟测：

```bash
python3 scripts/audit_helixmesh_skill.py \
  --asset-id sha256:<asset_id> \
  --smoke-cmd "python3 -m py_compile scripts/<entry>.py"
```

保存 JSON 报告：

```bash
python3 scripts/audit_helixmesh_skill.py --asset-id sha256:<asset_id> --output /tmp/skill-audit.json
```

## 通过标准

审核通过必须同时满足：

1. `SKILL.md` 存在，frontmatter 至少有 `name` 和 `description`。
2. `SKILL.md` 引用的脚本、资源、参考文档都能在包内找到。
3. Python 脚本能 `py_compile` 通过。
4. 可识别的第三方依赖已声明，或有明确安装/环境说明。
5. 远端资产的每个 supporting blob 都能下载，且大小/hash 与 manifest 匹配。
6. 远端资产能被重建到临时安装目录，路径没有逃逸、隐藏目录或绝对路径风险。
7. 用户指定的 `--smoke-cmd` 全部退出码为 0。

若任一硬门槛失败，退出码为 `1`；脚本本身运行失败或参数错误，退出码为 `2`。

## 审核输出

脚本输出 JSON，核心字段：

- `ok`: 是否通过
- `errors`: 必须修复的问题
- `warnings`: 建议修复的问题
- `checks`: 每个检查项的状态和证据
- `asset`: 远端资产摘要
- `local`: 本地 skill 摘要
- `staging_dir`: 远端资产临时安装目录（默认会删除；传 `--keep-staging` 保留）

## 发布前工作流

1. 先跑本地目录审核，确认脚本、模板、规则、参考资料没有漏。
2. 上传到 HelixMesh 后，立刻跑远端 asset 审核。
3. 审核远端 asset 时必须检查 blob GET 200；只看 `supporting_files_count` 不算通过。
4. 对刚发布的资产，建议加 `--recheck-delay-seconds 60` 做延迟复验，防止“刚发布能下载、稍后 blob 404”的 Hub 持久化问题。
5. 对有业务入口的 skill，再加一条安全的 `--smoke-cmd`，验证安装后命令能跑。
6. 只有 JSON 里 `ok: true`，才告诉用户“这个 skill 可以被别人复用”。
