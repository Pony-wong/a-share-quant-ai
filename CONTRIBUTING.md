# 参与开发

## 搭环境

需要 Python 3.11.5 或更高版本。改前端时另外需要 Node.js 20 或更高版本。

```bash
git clone https://github.com/Pony-wong/a-share-quant-ai.git
cd a-share-quant-ai
bash scripts/setup.sh     # 在项目里建独立环境 .env/，不改系统；Windows 双击“启动 A-Share Quant AI.bat”
bash scripts/start.sh     # 打开 http://127.0.0.1:8765
```

开发时可以换端口和数据目录，不影响自己平时用的那份数据：

```bash
ASQ_PORT=8771 ASQ_DATA_DIR=/tmp/asq-dev bash scripts/start.sh
```

代码结构见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

## 跑测试

以下命令在项目根目录运行；Windows 把 `.env/bin/python` 换成 `.env\Scripts\python.exe`。

```bash
(cd backend && ../.env/bin/python -m pytest -q tests)   # 离线测试，不联网
.env/bin/python scripts/smoke_test.py                   # 断网真实启动一遍，请求接口和首页
```

联网测试会访问免费数据源，改了取数代码才需要跑，请不要频繁运行：

```bash
(cd backend && ASQ_NETWORK_TESTS=1 ../.env/bin/python -m pytest -q tests/test_network.py)
```

前端改完要重新构建，并把 `frontend/dist` 一起提交，因为普通用户不装 Node.js：

```bash
cd frontend && npm ci && npx vite build
```

提交后，GitHub 会在 Linux、macOS、Windows 上自动再跑一遍。

## 提交前请确认

- 修了错误或改了计算，要有对应的测试；手续费、涨跌停、T+1 这类规则要附交易所或监管部门的来源链接。
- 界面文字让没接触过股票的人也能看懂。
- 没有带上个人数据：`data/` 目录、持仓、通知密钥、姓名、本机路径。

## 不接受

- **付费数据源或付费接口**，包括要注册付费账号才能用的。
- **荐股**：告诉别人买哪只、什么时候买，或暗示能赚钱。
- **自动真实下单**：连接证券账户、代替用户交易。
- **虚构数据**：取不到就写明取不到。合成数据只能出现在 `backend/tests/` 里。
