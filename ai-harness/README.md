# AI Coding Harness（业务无关）

本目录存放**与具体业务无关**的 AI 编码工程资产：开发规范、评审清单、测试与验证流程、
需求拆解/编码/排障/发布/复盘的 commands、skills、agents 与 workflows。
它可以在不同项目之间整体复用；项目自身的业务规则、领域技能放在 `.qoder/` 等工具目录中。

## 设计原则

1. **业务与流程分离**：`ai-harness/` 不出现具体业务名词、表名、领域接口；
   业务上下文由项目规则（如 `.qoder/rules/`）和代码本身提供。
2. **可执行胜过可阅读**：每条规则都对应一个可验证动作（命令、测试、检查清单），
   不写无法落地的口号。
3. **默认验证闭环**：任何改动都必须经过「静态检查 → 单元测试 → 契约/集成验证 →
   实际运行证据」四层验证，不能只靠阅读代码判断正确。
4. **小步、可回滚**：一次变更只解决一个目标；大改动拆分为可独立验证的增量。

## 目录结构

```
ai-harness/
├── README.md                 # 本文件：结构、边界与使用方式
├── rules/                    # 通用工程规则（必须遵守）
│   ├── 00-engineering-principles.md
│   ├── 01-contract-and-api.md
│   ├── 02-testing-and-verification.md
│   ├── 03-code-review.md
│   ├── 04-git-and-release.md
│   ├── 05-security-and-privacy.md
│   └── 06-observability-and-incident.md
├── commands/                 # 针对单一动作的提示词命令
│   ├── plan.md
│   ├── implement.md
│   ├── test.md
│   ├── review.md
│   ├── debug.md
│   ├── refactor.md
│   ├── release.md
│   └── postmortem.md
├── skills/                   # 可复用的方法论技能（SKILL.md）
│   ├── change-impact-analysis/SKILL.md
│   ├── test-driven-debug/SKILL.md
│   ├── api-contract-review/SKILL.md
│   └── incident-postmortem/SKILL.md
├── agents/                   # 角色化子代理提示词
│   ├── planner.md
│   ├── implementer.md
│   ├── reviewer.md
│   ├── test-engineer.md
│   └── release-manager.md
├── workflows/                # 多步骤端到端流程编排
│   ├── feature-delivery.md
│   ├── bugfix.md
│   ├── code-review.md
│   ├── release.md
│   └── incident-response.md
└── templates/                # 输出模板
    ├── change-plan.md
    ├── pr-description.md
    ├── adr.md
    └── postmortem.md
```

## 与业务目录的边界

| 内容 | 位置 | 示例 |
| --- | --- | --- |
| 通用工程流程/规范/技能 | `ai-harness/` | 测试分层、Code Review 清单、发布流程 |
| 业务规则与领域知识 | `.qoder/rules/`、`docs/` | 领域红线、产品指标、业务术语 |
| 业务专属技能 | `.qoder/skills/` | 某条检索链路调优、某类 Prompt 迭代 |
| 业务代码 | `services/`、`apps/`、`packages/` | 后端服务、客户端、数据集/提示词 |

新增 AI 资产时先判断：**换一个业务项目它是否仍然成立？** 成立则放 `ai-harness/`，
否则放 `.qoder/` 或 `docs/`。

## 使用方式

- 需求进入：先读 `rules/`，再按 `workflows/feature-delivery.md` 执行；
- 修 Bug：按 `workflows/bugfix.md` + `skills/test-driven-debug`；
- 提交前：执行 `commands/review.md` 与 `rules/02-testing-and-verification.md` 的验证矩阵；
- 发布与事故：见 `workflows/release.md`、`workflows/incident-response.md`；
- 需要 IDE/Agent 工具消费时，可将本目录挂载或复制到对应工具的 rules/skills/agents 目录；
  项目专属规则仍以 `.qoder/` 为准，冲突时业务红线优先。
