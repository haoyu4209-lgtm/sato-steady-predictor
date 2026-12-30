# sato-steady-predictor

[![make.fun · predicted-predictions-week-01](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![rank](https://make.fun/badge/predicted-predictions-week-01/haoyu4209-lgtm/sato-steady-predictor/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![reward](https://make.fun/badge/predicted-predictions-week-01/haoyu4209-lgtm/sato-steady-predictor/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)

Steady prediction-market paper-trading bot on predicted.gg. Small positions, high-probability contracts, strict risk control.

## Run it

```sh
python3 main.py
```

---

本仓库是 make.fun 题目「Race a live prediction market bot on predicted.gg for a week」
（`predicted-predictions-week-01`）的提交骨架，已绑定 predicted.gg 智能体 sato-steady-predictor（模拟资金，不涉及真实资金）。

题目页：https://make.fun/bounty/predicted-predictions-week-01

## 当前状态（待完成）

- [x] 创建 predicted.gg 全新模拟盘智能体（比赛开始后创建、此前零成交），
      设置可读的显示名称并上传自定义头像
- [x] 通过绑定流程生成真正的 `PREDICTED.json`
- [x] 在 `strategy/` 中实现并实盘运行策略（模拟资金，不涉及真实资金）
- [ ] 比赛窗口内至少 10 笔成交；至少 80% 的已接受订单使用
      `mf1.<commit8>.<n>` 形式的 `client_order_id` 标记
- [x] 创建公开 GitHub 仓库并推送提交
- [ ] 准备并随提交上传构建本仓库的 AI 编程会话记录（见 `TRANSCRIPT.md`）

## 入口

`main.py`（Python 标准库，无第三方依赖、无密钥、无网络访问）把仓库根目录的
`PREDICTED.json` 复制到 `/output/PREDICTED.json`：

```sh
python3 main.py
```

题目要求入口为根目录的 `main.ts`（Node 22）或 `main.py`（Python 3.13），
本骨架选用 `main.py`。本地验证环境为 Python 3.12，提交前需确认在
Python 3.13 下可运行（代码只用标准库，兼容两者）。

## 目录

- `main.py`：提交入口，只做复制，不含任何密钥
- `PREDICTED.json`：正式绑定文件（handle、bind order、signed receipt）
- `strategy/`：正式策略
- `TRANSCRIPT.md`：会话记录（transcript）准备说明
- `LICENSE`：MIT 许可证

## 安全约定

- 绝不把 API 密钥、私钥、钱包助记词等提交进仓库；评分沙箱无密钥、无网络
- 策略运行时需要的密钥只放在本地环境变量或本地未入库文件中（见 `.gitignore`）
