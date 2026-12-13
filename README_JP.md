# SwitchBot Plug Mini BLE Scanner (Python)

[English](README.md) | [日本語](README_JP.md)

SwitchBot プラグミニ（JP/US）のアドバタイズパケット（BLE Advertisement）を受信し、消費電力やリレー状態（ON/OFF）などをリアルタイムにパース・取得するPythonプログラムです。

---

## 特長

- **マルチプラットフォーム対応**:
  - `bleak` ライブラリを採用し、Windows (WinRT), macOS (CoreBluetooth), Linux (BlueZ) で動作。
  - macOS では OS 仕様によりデバイスアドレスがランダムな UUID になりますが、本プログラムではアドバタイズパケット内の Manufacturer Data に含まれる実 MAC アドレスを抽出・正規化して表示・フィルタリングします。
- **コネクションレス（パッシブスキャン）**:
  - デバイスと BLE ペアリング・接続を行わず、周期的にブロードキャストされるアドバタイズを受信・解析するため、高速かつ低負荷で複数台のモニタリングが可能です。
- **重複排除機能**:
  - シーケンス番号（Sequence Number）を追跡し、電力や状態の変化があったパケットのみを出力可能（`-a` で全パケット表示も可能）。
- **取得時刻（ミリ秒精度）の表示**:
  - 受信パケットの時刻をミリ秒精度で表示し、データ更新周期を容易にモニタリング可能。
- **過負荷検出 & Wi-Fi RSSI 取得**:
  - 15A超の過負荷（Overload）フラグや、プラグ本体の Wi-Fi 電波強度も解析して取得します。
- **CLI & モジュール利用**:
  - コマンドラインツールとして即時実行できるほか、他の Python プログラムからライブラリとしてもインポートして利用可能です。

---

## 取得可能な情報

| 項目 | 型 / 単位 | 説明 |
| :--- | :--- | :--- |
| **Timestamp** | `datetime` | 受信時刻（ミリ秒精度） |
| **MAC Address** | 文字列 (XX:XX:XX:XX:XX:XX) | プラグ本体の実 MAC アドレス (Big-endian) |
| **Power** | `float` (W) | 現在の有効消費電力 (0.1W 刻み) |
| **State** | `bool` (ON / OFF) | リレーの通電状態 |
| **Sequence** | `int` (1~255) | 状態更新ごとにインクリメントされるシーケンス番号 |
| **Overload** | `bool` | 許容電流（15A等）超過フラグ |
| **Flags** | `bool` | ディレイタイマー、通常タイマー、UTC時刻同期フラグ |
| **Wi-Fi RSSI** | `int` | プラグ本体が受信している Wi-Fi 信号強度 |
| **BLE RSSI** | `int` (dBm) | スキャン端末側の BLE 受信電波強度 |

---

## 必要要件

- CPython 3.10 以降
- Bleak が対応する OS と Bluetooth アダプター（macOS / CoreBluetooth、Linux / BlueZ、Windows 10/11 / WinRT）

---

## インストール & セットアップ

### CLI ツールとしてインストール（推奨）

#### GitHub Releases からインストール

[Releases ページ](https://github.com/Takahiro3D/switchbot-plug-py/releases)から `.whl` ファイルのURLを使ってインストールします。`X.Y.Z` はリリースのバージョンに置き換えてください：

```bash
pipx install https://github.com/Takahiro3D/switchbot-plug-py/releases/download/vX.Y.Z/switchbot_plug_py-X.Y.Z-py3-none-any.whl
# または
uv tool install https://github.com/Takahiro3D/switchbot-plug-py/releases/download/vX.Y.Z/switchbot_plug_py-X.Y.Z-py3-none-any.whl
```

#### 最新のソースからインストール

```bash
pipx install git+https://github.com/Takahiro3D/switchbot-plug-py
# または
uv tool install git+https://github.com/Takahiro3D/switchbot-plug-py
```

インストール後、`switchbot-plug --help` で動作確認できます。

#### macOS 常駐起動（`launchd`）

`launchd` からは、macOS Keychain に保存した API トークンを読み込むラッパースクリプト経由で `switchbot-plug` を起動します。上記の CLI をインストールした後、このリポジトリをクローンした状態で次の手順を実行してください。

1. API トークンを Keychain に保存します。入力内容は画面に表示されず、シェル履歴にも残りません：

   ```bash
   security add-generic-password -s switchbot-plug-api-token -a "$USER" -w
   ```

2. ラッパースクリプトを配置します：

   ```bash
   mkdir -p ~/.local/bin
   cp contrib/macos/run-switchbot-plug.sh ~/.local/bin/run-switchbot-plug.sh
   chmod +x ~/.local/bin/run-switchbot-plug.sh
   ```

3. テンプレートから launchd の設定を作成し、読み込みます。`https://your-worker.workers.dev` はご自身の Worker URL に置き換えてください：

   ```bash
   sed -e "s/__USER__/$USER/g" \
       -e "s/__LABEL__/com.$USER.switchbot-plug/g" \
       -e "s|__WORKER_URL__|https://your-worker.workers.dev|g" \
       contrib/macos/com.example.switchbot-plug.plist.template \
       > ~/Library/LaunchAgents/com.$USER.switchbot-plug.plist

   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.$USER.switchbot-plug.plist
   ```

### ソースコードから実行（開発用）

```bash
cd switchbot-plug-py

# 仮想環境作成
python3 -m venv .venv
source .venv/bin/activate  # Windows の場合は .venv\Scripts\activate

# 依存パッケージのインストール
pip install -e ".[dev]"
```

---

## 使い方

### クラウドへのアップロード

Cloudflare Worker のベースURLと Bearer トークンを指定すると、
解析済みのテレメトリを Worker に転送できます。

```bash
python main.py \
  --worker-url https://your-worker.workers.dev \
  --token "$SWITCHBOT_PLUG_API_TOKEN"
```

クライアントは最大60件ずつ `POST /v1/readings/batch` に送信します。
バッファが60件に達した場合、またはパケット受信時に最終送信から5分経過した場合に送信します。
未送信データはデフォルトでSQLiteキューに保存され、Workerから成功応答を受け取った後に削除されます。
そのため、ネットワークエラー、プロセス再起動、電源断の後もキューから再送できます。
終了時にも最終送信を試みます。

SQLiteファイルはユーザーごとのアプリケーション状態ディレクトリに作成されます
（macOSでは `~/Library/Application Support/SwitchBot Plug/queue.sqlite3`）。
保存先は `--queue-db-path /path/to/queue.sqlite3` で変更できます。
永続化が不要な場合は `--queue-backend memory` を指定できますが、プロセス終了時に未送信データは失われます。

事前にWorkerのデプロイとAPIトークンの設定が必要です。
クライアントは `Authorization: Bearer <token>` を送信し、トークンをテレメトリ本文に含めません。

### 基本的な実行（周囲の全プラグミニをスキャン）

```bash
python main.py
```
または
```bash
python -m switchbot_plug.cli
```

出力例:
```text
=== SwitchBot Plug Mini BLE Scanner (Python) ===
Filter MAC : None (monitoring all Plug Minis)
Deduplicate: ON (changes only)
Mode       : Text output
Timeout    : Indefinite (Press Ctrl+C to stop)
------------------------------------------------
[12:28:30.123] [PLUG] MAC=0C:4E:A0:36:08:46 RSSI=-55dBm Power= 12.3W State=ON  Seq=0x01 Overload=0
[12:28:35.240] [PLUG] MAC=0C:4E:A0:36:08:46 RSSI=-56dBm Power= 12.8W State=ON  Seq=0x02 Overload=0
```

### オプション一覧

```text
usage: switchbot-plug [-h] [-m MAC] [-a] [-d] [-j] [-t TIMEOUT]
                      [--worker-url WORKER_URL] [--token TOKEN]
                      [--queue-backend {sqlite,memory}]
                      [--queue-db-path QUEUE_DB_PATH]

SwitchBot Plug Mini BLE Advertisement Scanner (Cross-platform Python)

options:
  -h, --help            show this help message and exit
  -m, --mac MAC         Target MAC address to filter (e.g. 0C:4E:A0:36:08:46).
  -a, --all             Disable deduplication; show every received advertisement packet.
  -d, --debug           Enable debug logs and hex dump of raw advertisement payload.
  -j, --json            Output data as newline-delimited JSON objects.
  -t, --timeout TIMEOUT Scan timeout in seconds (0 = continuous until Ctrl+C).
  --worker-url WORKER_URL
                        Cloudflare Worker base URL for batch telemetry upload.
  --token TOKEN         Bearer token for Cloudflare Worker authentication.
  --queue-backend {sqlite,memory}
                        Upload queue storage backend (default: sqlite).
  --queue-db-path QUEUE_DB_PATH
                        SQLite upload queue path (default: per-user application state directory).
```

#### 例1: 特定の MAC アドレスのみフィルタリング
```bash
python main.py -m 0C:4E:A0:36:08:46
```

#### 例2: デバッグモード（RAW パケットの Hex ダンプ表示）
```bash
python main.py -d
```

#### 例3: 重複排除を無効化（全パケット表示）
```bash
python main.py -a
```

#### 例4: JSON 形式で出力（外部スクリプト連携・ログ保存用）
```bash
python main.py -j
```
出力例:
```json
{"mac": "0C:4E:A0:36:08:46", "sequence": 1, "is_on": true, "power_w": 12.3, "overload": false, "delay_flag": false, "timer_flag": false, "sync_utc_time_flag": true, "wifi_rssi": 80, "ble_rssi": -55, "raw_payload": "0c4ea036084601800450007b", "timestamp": "2026-11-24T12:28:30.123456"}
```

---

## Python コードからのライブラリ利用

```python
import asyncio
from switchbot_plug.scanner import SwitchBotPlugScanner
from switchbot_plug.models import PlugMiniData

def on_data_received(data: PlugMiniData):
    print(f"[{data.timestamp}] {data.mac}: {data.power_w} W, State={'ON' if data.is_on else 'OFF'}")

async def main():
    scanner = SwitchBotPlugScanner(
        callback=on_data_received,
        target_mac="0C:4E:A0:36:08:46",  # 省略時は全デバイス
        deduplicate=True,                 # シーケンス番号変更時のみ通知
    )
    # 30秒間スキャン (0 または指定なしで継続)
    await scanner.scan(timeout=30)

if __name__ == "__main__":
    asyncio.run(main())
```

---

## 各 OS での注意点

- **macOS**:
  - 初回実行時、ターミナル（Terminal.app / iTerm / VSCode 等）に「Bluetooth の使用を許可しますか？」というプロンプトが表示される場合があります。「許可」を選択してください。
- **Linux (Raspberry Pi / Ubuntu 等)**:
  - BlueZ が必要です（`sudo apt install bluez`）。
  - BLE スキャンには通常権限が必要なため、`sudo setcap cap_net_raw,cap_net_admin+eip $(which python3)` を実行するか、ユーザーを `bluetooth` グループに追加してください。
- **Windows**:
  - Windows 10/11 の標準 Bluetooth スタック (WinRT) で追加設定なしに動作します。

---

## テスト実行

```bash
python3 -m unittest discover -s tests -v
```
