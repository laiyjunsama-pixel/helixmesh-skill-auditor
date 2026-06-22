# HelixMesh Skill Auditor

HelixMesh skill 发布前/发布后审核工具。它检查的不只是“能上传”，而是“别人安装后是否能用”。

## 安装

```bash
git clone https://github.com/laiyjunsama-pixel/helixmesh-skill-auditor.git
mkdir -p ~/.codex/skills
ln -s "$PWD/helixmesh-skill-auditor" ~/.codex/skills/helixmesh-skill-auditor
```

也可以把仓库目录复制到 `~/.codex/skills/helixmesh-skill-auditor`。

## 审核本地 skill

```bash
python3 scripts/audit_helixmesh_skill.py --skill-dir /path/to/skill
```

保存 JSON 报告：

```bash
python3 scripts/audit_helixmesh_skill.py --skill-dir /path/to/skill --output /tmp/skill-audit.json
```

## 审核 HelixMesh 远端 asset

```bash
python3 scripts/audit_helixmesh_skill.py --asset-id sha256:<asset_id>
```

如需指定 Hub：

```bash
python3 scripts/audit_helixmesh_skill.py \
  --asset-id sha256:<asset_id> \
  --hub-url https://helixmesh-api.omnieye.dev
```

## 带 smoke test

```bash
python3 scripts/audit_helixmesh_skill.py \
  --skill-dir /path/to/skill \
  --smoke-cmd "python3 -m py_compile scripts/entry.py"
```

## 通过标准

- `SKILL.md` 存在，frontmatter 含 `name` 和 `description`。
- `SKILL.md` 引用的 `scripts/`、`assets/`、`references/`、`templates/` 文件真实存在。
- Python 脚本能通过 `py_compile`。
- 第三方依赖在文档或依赖文件中声明。
- 远端 HelixMesh asset 的 supporting blobs 能下载，且大小和 SHA-256 匹配。
- 指定的 smoke command 返回 0。

## 验证本仓库

```bash
python3 -m py_compile scripts/audit_helixmesh_skill.py
python3 -m pytest tests
```

脚本只依赖 Python 标准库；测试需要 `pytest`。

## License

MIT
