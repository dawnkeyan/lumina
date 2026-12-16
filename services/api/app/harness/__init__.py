"""Agent Harness 通用运行时（与具体业务解耦）。

目录边界：
- app/harness/  通用运行态：Workspace/Session/Turn/Message/ToolCall/Artifact、
  状态机、事件日志、检查点、幂等、SSE、任务分发
- app/agents/   业务工作流：把情绪教练的节点编排适配成 Harness Workflow
- app/effect/   LLM 效果工程化：标签、置信度、相似案例、HITL、灰度、评测与 SFT 导出
"""
