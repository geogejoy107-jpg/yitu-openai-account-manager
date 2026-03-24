---
name: yitu-openai-account-manager
description: OpenClaw/OpenAI multi-account manager for Codex and Cockpit-based workflows. Wraps OpenClaw multi-account auth, Codex account snapshots, proactive quota-based account rotation, and optional Cockpit→OpenClaw sync. Use when you need to inspect saved accounts, import/sync Codex login state into OpenClaw, auto-select the healthiest account from real quota probes, or install local launchd-based runtime helpers.
---

# Yitu OpenAI Account Manager

统一管理 OpenClaw `openai-codex` 账户、Codex CLI 登录态和可选的 Cockpit 账户同步。

## 组件

- `openclaw-openai-multi-account`
  - 管理 OpenClaw OAuth 账户快照
  - 读取真实 5h / weekly quota
  - 支持 `auto` 主动切号
- `codex-account-switcher`
  - 管理 `~/.codex/auth.json` 与 `~/.codex/accounts/*.json`
  - 用于 Codex CLI 侧查看 / 切换 / 自动选择
- 本 skill 的整合层
  - Codex → OpenClaw 同步
  - 可选 Cockpit → Codex/OpenClaw 跟随同步
  - 本地 launchd runtime 安装脚本
  - 配置模板与状态对齐检查

## 配置

默认配置在：

- `config/default.json`
- `config/local.example.json`

本地覆写放到：

- `config/local.json`

也可通过环境变量覆盖：

- `OPENCLAW_WORKSPACE_DIR`
- `OPENCLAW_PRIMARY_AGENT`
- `OPENCLAW_RUNTIME_PROBE_AGENT`
- `OPENCLAW_RUNTIME_PROBE_WORKSPACE`
- `OPENCLAW_GATEWAY_LAUNCHD_LABEL`
- `YITU_OPENAI_ACCOUNT_MANAGER_CONFIG`
- `CODEX_HOME`
- `OPENCLAW_HOME`

## 常用命令

### 查看状态
```bash
skills/yitu-openai-account-manager/scripts/yitu-openai-account-manager.sh status
```

### 查看 OpenClaw 账户并真实 probe quota
```bash
skills/yitu-openai-account-manager/scripts/yitu-openai-account-manager.sh list --probe
```

### 添加新 OpenClaw 账户快照
```bash
skills/yitu-openai-account-manager/scripts/yitu-openai-account-manager.sh add --name work
```

### 切换到指定 OpenClaw 账户
```bash
skills/yitu-openai-account-manager/scripts/yitu-openai-account-manager.sh use work
```

### 自动选择最优 OpenClaw 账户
```bash
skills/yitu-openai-account-manager/scripts/yitu-openai-account-manager.sh auto --json
```

### 查看 Codex CLI 已保存账户
```bash
skills/yitu-openai-account-manager/scripts/yitu-openai-account-manager.sh codex-list
```

### 把当前 Codex CLI 登录态同步进 OpenClaw
```bash
skills/yitu-openai-account-manager/scripts/yitu-openai-account-manager.sh codex-sync-current --name work
```

### 切换 Codex CLI 账户并同步到 OpenClaw
```bash
skills/yitu-openai-account-manager/scripts/yitu-openai-account-manager.sh codex-use-openclaw work
```

### 安装本地 runtime wrappers / launchd
```bash
python3 skills/yitu-openai-account-manager/scripts/install_runtime.py --reload
```

## 设计原则

1. 账户快照不覆盖
2. 主动切号优先依赖真实 quota probe，而不是事后错误计数
3. OpenClaw auth 与 Codex auth 尽量保持可观测、可同步、可回滚
4. 本机路径和服务标签尽量通过配置层生成，而不是硬编码在分发文件里

## 备注

- 这是整合层 skill，不重复实现底层多账号能力
- 如果只需要发布 / 安装 skill，本目录已经足够；本机私有运行时细节应放在 `config/local.json` 或环境变量中
