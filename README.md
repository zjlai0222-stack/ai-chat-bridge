# AI Chat Bridge

用本機橋接器控制 **ChatGPT / Gemini** 網頁版:送出 prompt、等待回答、取回文字。Qwen 和 Meta AI 不接。
架構參考 Kimi WebBridge(Chrome Extension + chrome.debugger/CDP),但改為**免建置、純標準庫**,方便直接修改。

```
你的程式 / CLI ──HTTP──> bridge_server.py ──WebSocket──> Chrome 擴充套件 ──CDP──> AI 網站分頁
                :8788                      :8765/ws
```

## 檔案結構

```
ai-chat-bridge/
├── extension/            # Chrome 擴充套件(免建置,直接載入)
│   ├── manifest.json
│   ├── background.js     # WebSocket 客戶端 + 各站 DOM 適配器(選擇器在此調整)
│   ├── popup.html / popup.js
│   └── icon/
├── bridge_server.py      # 本機伺服器(Python 標準庫,無需 pip install)
├── bridge_cli.py         # 命令列客戶端
└── bridge_token.txt      # 首次啟動自動產生的 API token
```

## 安裝與啟動(約 2 分鐘)

1. **啟動伺服器**
   ```bash
   python bridge_server.py
   ```
   看到 `WebSocket listening on ws://127.0.0.1:8765/ws` 即就緒。

2. **載入擴充套件**
   - Chrome 打開 `chrome://extensions`,開啟右上角「開發人員模式」
   - 按「載入未封裝項目」,選擇 `ai-chat-bridge/extension` 資料夾
   - 擴充套件會自動連上本機伺服器;點工具列圖示,popup 顯示「已連線」即成功

3. **登入各 AI 網站**
   - 在 popup 點 ChatGPT / Gemini 按鈕開啟分頁,**手動登入一次**
   - Bridge 只操作你已登入的分頁,不經手帳密

## 使用方式

### CLI

```bash
python bridge_cli.py health                     # 檢查擴充套件是否連線
python bridge_cli.py status gemini              # 分頁狀態(是否登入、訊息數)
python bridge_cli.py prepare gemini             # 檢查登入/輸入框(必要時自動展開縮到最小的 Chrome)
python bridge_cli.py ask gemini "用三句話解釋量子糾纏"
python bridge_cli.py ask gemini "複雜問題" --model 延伸思考
python bridge_cli.py ask gemini "接續上面" --keep   # 沿用目前分頁的對話
python bridge_cli.py read gemini                # 讀取最後一則回答
python bridge_cli.py restart gemini             # 關掉該站所有分頁,開全新分頁
```

**常用參數(ask):**

| 參數 | 說明 |
|---|---|
| `--keep` | 沿用目前分頁的對話(預設每次 ask 都關掉分頁、開新對話) |
| `--fresh` | 相容用語,等同預設行為 |
| `--model 延伸思考` | 送題前切換模型(Gemini 選單:3.5 Flash-Lite / 3.6 Flash / 3.1 Pro / 延伸思考) |
| `--timeout 秒` | 只是安全上限(預設 600),回答一生成就立刻返回;逾時也能用 `read` 拿回 |

**輪詢策略:** 前 90 秒每秒查一次(搶快),之後每 5 秒查一次(長思考不中斷)。

**回應時間實測參考:** Flash 約 10–20 秒;延伸思考通常 30–90 秒,偶爾 2–4 分鐘。

站名只有 `chatgpt` 和 `gemini`。Gemini 有完整驗證；ChatGPT 仍需在已登入分頁實測。

### HTTP API(任何語言都能接)

```bash
curl -X POST http://127.0.0.1:8788/ask \
  -H "Content-Type: application/json" \
  -H "X-Bridge-Token: <bridge_token.txt 內容>" \
  -d '{"site":"chatgpt","prompt":"你好","timeoutSec":240}'
```

回應:`{"ok": true, "result": {"text": "...", "completed": true, ...}}`

### Python 整合

```python
import json, urllib.request
req = urllib.request.Request(
    "http://127.0.0.1:8788/ask",
    data=json.dumps({"site": "gemini", "prompt": "..."}).encode(),
    headers={"Content-Type": "application/json", "X-Bridge-Token": TOKEN},
)
resp = json.loads(urllib.request.urlopen(req, timeout=360).read())
print(resp["result"]["text"])
```

## 給 Kilo Code 使用

### 方式 A(推薦):MCP server

1. 確認 `python bridge_server.py` 已在執行、Chrome 擴充套件已連線。
2. Kilo Code 面板 → **MCP Servers** 圖示 → **Edit MCP Settings**,加入:

```json
{
  "mcpServers": {
    "ai-chat-bridge": {
      "command": "C:\\Users\\laido\\AppData\\Local\\Programs\\Python\\Python312\\python.exe",
      "args": ["C:\\Users\\laido\\Documents\\kimi\\workspace\\ai-chat-bridge\\mcp_bridge_server.py"]
    }
  }
}
```

3. 儲存後 Kilo 會出現 4 個工具:`ask_ai`、`read_last_reply`、`ai_tab_status`、`new_ai_chat`。
4. 直接對 Kilo 說:「用 ask_ai 問 chatgpt:……」即可。

注意:`ask_ai` 預設最長等 240 秒;若 Kilo 的 MCP 工具逾時較短,請在 Kilo 設定調大,或把問題拆小。

### 方式 B:自訂指令(不用 MCP)

在專案放 `.kilocode/rules/ai-bridge.md`(或 Kilo 全域 custom instructions)寫:

```
當需要諮詢其他 AI(ChatGPT/Gemini)時,用 terminal 執行:
python C:\Users\laido\Documents\kimi\workspace\ai-chat-bridge\bridge_cli.py ask <site> "<prompt>"
站名:chatgpt | gemini。若回報 server 未啟動,先執行 python bridge_server.py。
```

## 自動啟動 Chrome(Windows)

橋接器收到 `/ask` 或 `/command` 時,如果擴充套件沒連上,會自己啟動 Chrome,最多等 30 秒讓擴充套件連上:

- 只啟動 Chrome 程序,**不登入**、不碰密碼或 cookie。ChatGPT / Gemini 要登入的話,仍須你本人登一次,Chrome 之後會記住。
- Chrome **已經在跑**但擴充套件沒連上時**不會**再開第二個(那表示擴充套件被停用或沒載入),直接回明確的錯誤。
- 60 秒冷卻,不會連續狂開;開不起來、找不到 `chrome.exe`、等不到連線都會回具體原因。
- 環境變數:`AICB_AUTO_LAUNCH_CHROME=0` 關閉;`AICB_CHROME_PATH` 指定 `chrome.exe`;
  `AICB_CHROME_PROFILE` 指定設定檔資料夾名(例如 `Default`、`Profile 1`),不設就是 Chrome 自己選的最近使用設定檔。
- 只支援 Windows。分頁本來就會自動開(對沒有分頁的網站下指令時會自己開),這裡補的是 Chrome 程序本身。

目前只有假程序的單元測試(`tests/test_chrome_launcher.py`),**還沒有在真實 Windows 機器上驗證**。
## Gemini Neon 五帳號輪值

只在授權的五個帳號(前綴 `jimj`、`baol`、`roob`、`zhij`、`baoc`)之間切換,不碰其他帳號。

- 每次 `ask gemini` 先重啟分頁,**再**讀頁面上的帳號前綴;讀不到就直接報錯,不猜。
- 撞到額度牆(送題前或回覆本身是額度訊息)就把該帳號記為用盡,切到下一個授權帳號,
  然後重送同一題。五個都用盡就回 `gemini neon quota exhausted and no other authorized account`,不無限重試。
- 回應的 `result.account` 是實際回答的帳號前綴(不含 e-mail),審查紀錄要寫這個。
- 狀態存在 `neon_state.json`(已 gitignore,只有前綴、`/u/N` 索引和到期時間)。
  用盡標記預設 3600 秒後失效,可用環境變數 `NEON_EXHAUSTED_TTL_SEC` 調整。
  **這個數字是假設,不是 Gemini 官方額度重置時間。** 過期後帳號會被再試一次,若又撞牆就重新標記。
- `/u/N` 索引可能因帳號登入/登出而改變,所以快取只當提示:切過去後一定重新讀前綴確認,
  對不上就重新探測一次。
- 同一時間只處理一個 `ask`(共用同一個瀏覽器分頁)。第二個呼叫者最多等 30 秒,之後回 HTTP 429。

這些只有假瀏覽器單元測試(`tests/test_neon_rotation.py`),**還沒有真實登入 Chrome 的端到端驗證**。

### 給 Hermes / 其他程式

用 `bridge_cli.py ask <chatgpt|gemini> "<prompt>" --json`,或直接 `POST /ask`。
成功與否看 `ok`;`result.account`(Gemini)是回答的帳號;`result.completed` 為 false 不能當成功。
Hermes 不需要自己切帳號。

## 按編號指定帳號(1~5)

自動輪值之外,呼叫端也可以**指定某個授權帳號**,用編號 1~5:

| 編號 | 前綴 |
|---|---|
| 1 | `jimj` |
| 2 | `baol` |
| 3 | `roob` |
| 4 | `zhij` |
| 5 | `baoc` |

```bash
python bridge_cli.py ask gemini "幫我審這段程式" --account 3      # 固定用第 3 個帳號
python bridge_cli.py ask gemini "同上，換一個帳號" --account 5
```

```bash
curl -X POST http://127.0.0.1:8788/ask \
  -H "Content-Type: application/json" -H "X-Bridge-Token: <token>" \
  -d '{"site":"gemini","prompt":"你好","account":2}'
```

規則(和自動輪值不同,指定就是指定):

- **不會換到別的帳號**。指定第 2 個,就只有第 2 個;撞額度牆就回錯誤,不會偷偷用第 3 個。
- 該帳號沒在這個 Chrome 設定檔登入 → `gemini neon account 4 is not signed in on this Chrome profile (no page showed it)`。
- 該帳號已被標記額度用盡 → `gemini neon account 2 is marked quota-exhausted; pick another number or wait for the TTL`。
- 編號超出 1~5 → HTTP 400 `account 9 is not one of the 5 authorized accounts (use 1..5)`,而且**還沒動到任何分頁**。
- `account` 只給 `site: "gemini"`;給 `chatgpt` 會回 400 `account only applies to site gemini`。
- 回應會帶 `result.accountNumber`(你指定的編號)與 `result.account`(實際回答的前綴)。

## 782(公司副工頭座)建置狀態

782 沒有手動安裝 Chrome 擴充套件,所以這裡能驗到的上限是「伺服器與 CLI 正常、單元測試全綠」:

- 已在 782 建置並可啟動:
  ```bash
  AICB_WS_PORT=8775 python bridge_server.py
  ```
  輸出(實測):`WebSocket listening on ws://127.0.0.1:8775/ws`、`HTTP API listening on http://127.0.0.1:8788`、`ready.`
- **為什麼不是預設的 8765**:782 上 `C:\Users\martinlai\daemon\mail_bridge\mail_bridge.py`(PID 常駐)已經佔用 `127.0.0.1:8765`。預設值仍是 8765(和 charlie 一致),782 用環境變數 `AICB_WS_PORT=8775` 避開。
- 埠被佔用時現在會在啟動就失敗並講清楚(以前是背景執行緒丟 Traceback、HTTP 卻照樣起來裝沒事):
  ```
  [bridge] cannot bind ws://127.0.0.1:8765/ws ([WinError 10048] ...). Another program already
  owns that port (on 782 it is daemon/mail_bridge); set AICB_WS_PORT to a free port ...
  ```
  離開碼 2,HTTP 不會起。
- 可設的環境變數:`AICB_WS_PORT`(預設 8765)、`AICB_HTTP_PORT`(預設 8788)、`AICB_BASE_URL` 或 `AICB_HTTP_PORT`(CLI 端)、`AICB_AUTO_LAUNCH_CHROME=0`(不自動開 Chrome)。
- `python bridge_cli.py health` 在 782 回 `extension_connected: false`(沒有 Chrome 擴充套件),這是預期結果,不是故障。
- **需要 charlie 的 Chrome 才能實測的步驟**:載入 `extension/`(若要連 782 的伺服器,`extension/background.js` 的 `DEFAULT_WS_URL` 要改成 `ws://127.0.0.1:8775/ws`)、登入 ChatGPT/Gemini、`ask` 送題與取回回答、五個 Neon 帳號的實際切換(編號 1~5 只是在本機用假瀏覽器驗證選號邏輯)。
- 本機驗證指令:
  ```bash
  python -m pytest -q --basetemp=.pytest_tmp/run -p no:cacheprovider
  ```
  Windows 上若 `%TEMP%` 被別的帳號佔住,pytest 內建的 tmp 清理會 `PermissionError`,所以固定帶 `--basetemp`。

## 常見問題

- **「extension not connected」** → 確認 Chrome 有開、擴充套件已載入、popup 顯示已連線。
- **「composer not found」** → 該站未登入,或網站改版導致選擇器失效。
- **選擇器失效(網站改版)** → 打開 `extension/background.js` 最上方的 `SITES` 設定,更新該站的
  `composer` / `sendBtn` / `messages` 等 CSS 選擇器即可,改完在 `chrome://extensions` 按重新載入。
- **回答被截斷/逾時** → `ask` 預設等 240 秒;長回答請加大 `--timeout`。逾時時仍會回傳目前已產生的文字(`completed: false`)。
- **分頁上方出現「正在偵錯」橫幅** → 這是 chrome.debugger(CDP)的正常提示,命令執行完會自動消失。

## 支援的命令

| action     | 說明                                   |
|------------|----------------------------------------|
| `ask`      | 送出 prompt 並等待回答完成,回傳文字   |
| `status`   | 分頁狀態:URL、是否找到輸入框、訊息數   |
| `read`     | 讀取最後一則 AI 回答                   |
| `new_chat` | 開新對話(找不到按鈕時回首頁)          |
| `open`     | 開啟/切到該站分頁                      |
| `navigate` | 開新分頁到任意 URL                     |

## 注意事項

- 僅綁定 `127.0.0.1`,不對外開放;HTTP API 需要 `bridge_token.txt` 的 token。
- 透過操作你自己的瀏覽器分頁運作,使用時請遵守各服務的使用條款。
- 各站 UI 改版頻繁,選擇器集中放在 `background.js` 的 `SITES`,方便維護。
