# fantia-downloader

Fantia のファンクラブ投稿を、閲覧権限がある範囲で一括保存する Python CLI である。画像・ブログ本文・添付ファイル（動画を含む）を取り、ファンクラブごとにオフラインの HTML ビューワーを同梱する。

ブラウザ拡張ではなく CLI を本体としている。ファンクラブ単位の長時間・大量取得では、再開・差分スキップ・間隔の制御がしやすいためである。

## 目次

- [必要環境とインストール](#必要環境とインストール)
- [最初の実行](#最初の実行)
- [日常の使い方](#日常の使い方)
- [保存先とビューワー](#保存先とビューワー)
- [再開と検証と移行](#再開と検証と移行)
- [設定ファイル](#設定ファイル)
- [リファレンス](#リファレンス)
- [仕組み](#仕組み)
- [注意](#注意)

## 必要環境とインストール

- Python 3.12 以上
- [uv](https://github.com/astral-sh/uv)
- Fantia にログイン済みの Cookie `_session_id`

Pillow（サムネイル）は通常の依存に含まれる。ブラウザから Cookie を読む場合だけ追加コンポーネントが要る。

```bash
uv sync
uv sync --extra browser
```

## 最初の実行

`_session_id` はアカウントへのフルアクセスと同等である。値そのものをシェル履歴やチャットに残さない。常用はファイルか、ブラウザからの読み取りにする。

Windows の Chrome / Edge 系は App-Bound 暗号化のため、Cookie を直接読めないことが多い。Firefox、または手元で書き出した `cookies.txt` を使う。

### Firefox から読んで保存する

対象の Firefox で [Fantia](https://fantia.jp) にログインした状態で実行する。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-from-browser firefox --save-cookies
```

ログイン確認のあと、`_session_id` を1行のファイルへ書く。保存先は `FANTIA_COOKIES_FILE`、設定の `cookies_file`、なければ次のデフォルトである。既存ファイルは上書きする。値はログに出さない。権限は現在のユーザーだけが読み書きできるようにする。

- Windows: `%APPDATA%\fantia-downloader\cookies.txt`
- その他: `~/.config/fantia-downloader/cookies.txt`

次回からは Cookie の指定を省ける。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345
```

`--save-cookies` は `--verify` と同時に使えない。

### cookies.txt を自分で置く

1. ブラウザで Fantia にログインする
2. `_session_id` を次のどちらかで保存する
   - Netscape 形式の `cookies.txt`（fantia.jp だけをエクスポートする）
   - 値だけを1行書いたテキスト
3. 上のデフォルトパスに置く。別の場所に置くときは、設定の `cookies_file` にそのパスを書く

置いたあとの実行に Cookie の引数は要らない。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345
```

`--cookies-file` は、その実行だけ別のファイルを使うときのための指定である。相対パスの基準は、コマンドを実行したディレクトリである。設定ファイルのディレクトリではない。`cookies.txt` とだけ書くとカレントディレクトリのファイルを探し、`%APPDATA%\fantia-downloader\cookies.txt` は見ない。フラグだけを書いてパスを省くと、引数不足で止まる。設定のファイルを使うときはフラグ自体を書かない。

設定置き場をこの実行だけ明示するときは、絶対パスを渡す。

```powershell
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-file "$env:APPDATA\fantia-downloader\cookies.txt"
```

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-file ~/.config/fantia-downloader/cookies.txt
```

標準入力から1行渡すこともできる。値はシェル履歴に残るので、常用にはしない。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-file -
```

Windows では他ユーザーから読めないよう、ファイルのアクセス権を制限する。

対応ブラウザは `chrome`, `chromium`, `edge`, `brave`, `firefox`, `opera`, `opera-gx`, `vivaldi`, `librewolf`, `arc` である。プロファイルは Chromium 系のみ `chrome:Profile 1` の形で指定できる。`/` や `..` は拒否する。Firefox は起動中でも読めることが多い。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-from-browser firefox
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-from-browser "chrome:Profile 1"
```

上の2つは Cookie をファイルへ書かない。残すときは `--save-cookies` を足す。

解決の優先順位、環境変数、非推奨の `-c/--cookie` は [認証](#認証) にまとめてある。

## 日常の使い方

URL をそのまま渡す。ファンクラブ URL はそのファンクラブの投稿一覧をたどる。投稿 URL はその1件だけを取る。`/posts` 付きのファンクラブ URL も同じ一覧である。設定に `cookies_file` と `output` があるときは、Cookie も保存先も書かない。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345
uv run fantia-downloader https://fantia.jp/posts/67890
uv run fantia-downloader https://fantia.jp/fanclubs/12345/posts
```

複数 URL は空白で続ける。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 https://fantia.jp/posts/67890
```

新しい方から件数を限る。一覧を何ページまで見るかは別の上限である。`--max-pages 1` は先頭ページだけを見る。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 -l 10
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --max-pages 1
```

保存せず、新しいファイル数と既にあるファイル数だけをログに出す。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --dry-run
uv run fantia-downloader https://fantia.jp/posts/67890 --dry-run
```

この実行だけ保存先、間隔、同時接続を変える。同じ項目が設定にあっても、コマンドの値が優先される。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 -o D:/fantia --interval 1 --concurrency 1
```

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --include-thumb
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --deep-check
uv run fantia-downloader https://fantia.jp/fanclubs/12345 -v
```

`--include-thumb` は投稿サムネイルも保存する。`--deep-check` は既存ファイルを HEAD で確認する。`-v` は通信の詳細を出す。

メディアを共有フォルダへ置き、索引の SQLite だけローカルに分ける。

```powershell
uv run fantia-downloader https://fantia.jp/fanclubs/12345 -o //192.168.1.10/share/fantia --database D:/fantia/fantia-archive.sqlite
```

旧形式 `fanclub 12345` / `post 67890` も受け付ける。新規の呼び出しは URL にする。

同じ保存先に対する同時実行はできない。2本目はロックエラーで終了する。

## 保存先とビューワー

既定の保存先は `downloads` である。設定の `output` または `-o` で変えられる。

```text
downloads/
  fantia-archive.sqlite
  fanclub_12345/
    index.html
    texts.json
    viewer/
      post_67890.js
      thumbs/67890/100_1.jpg
      vendor/
    post_67890/
      metadata.json
      100_1.jpg
      200_3.mp4
```

`index.html` をブラウザで開く。サーバーは不要である。ファンクラブ名、投稿日時、本文、画像、動画をそのフォルダだけで閲覧できる。投稿を数千件にしても、一覧は画面内の行だけを描画する。日付は日本時間で `2025年7月30日(水)` と出す。API が `Mon, 01 Jan 2024 00:00:00 +0900` のような文字列でも、同じ形に直す。

`texts.json` は `index.html` と同じ階層に置く。投稿のタイトルと、コンテンツごとのタイトル・本文を、一覧と同じ順でまとめる。本文は `metadata.json` のままで、`[image:…]` も残す。変更前の投稿タイトルは `title_history`、変更前のコンテンツは `revisions` として同じファイルに残す。空のタイトルと、空白だけの本文は書かない。タイトルが `post-body` のときも書かない。期限切れ・権限不足・不明・引き継ぎのコンテンツは、本文が無くても残し、`kind` を付ける。`skipped_contents` にあるものも同じ並びに足す。すでに `contents` へ入っている ID は重ねない。検索用に `index.html` へ入れる本文は、画像マーカーを除いて空白を畳んだ全文である。変更前のタイトルと本文も検索に含める。画面に出す本文は `viewer/post_{id}.js` の全文である。変更前は「以前のタイトル」「以前の本文」として畳んで出す。

一覧は新しい順で、月ごとに見出しを付ける。同じ日時は投稿 ID の大きい順、日付を読めない投稿は末尾の「日付なし」に置く。投稿 ID は一覧のタイトル横と、本文見出しの脇に出す。本文側の ID は `https://fantia.jp/posts/{id}` を別タブで開く。検索は投稿 ID にも当たる。

投稿リードの本文は各投稿の先頭に置く。その内部 ID `post-body` は画面に出さない。それ以外のコンテンツは、見出しの脇にコンテンツ ID を出す。権限不足などの ID は本文の下の件数に添える。カバー画像が無い投稿は、左の一覧に画像のプレースホルダを出す。

ビューワーの主な操作:

| 操作 | 結果 |
| --- | --- |
| 検索欄 | 投稿 ID、タイトル、タグ、本文全体を絞り込む |
| 年月 | その月の先頭投稿へ移動する |
| 一覧にフォーカスして J / K または ↑ / ↓ | 前後の投稿を開く |
| 画像クリック | 元ファイルを Viewer.js で拡大する。ホイールで拡大縮小でき、ファイル名、ファイルサイズ、ピクセル数を出す。← / → で移動し、Esc か背景クリックで閉じる |
| 動画サムネイル | その動画だけを Plyr で再生する。枠は動画の縦横比に合う。プレイヤーにフォーカスがあるとき、スペースで再生と一時停止 |
| アドレスの `#post_67890` | その投稿を開いた状態で読み直せる |

動画は画像と同じサムネイルとして並ぶ。クリックすると、その1本だけを Plyr で再生する。`.mp4` `.m4v` `.webm` は再生する。`.mov` は再生を試み、失敗したら「ファイルを開く」を出す。`.mkv` `.avi` `.wmv` `.mpeg` `.mpg` は最初から再生できない旨を出し、リンクで関連付けられたアプリから開ける。サムネイルは `ffmpeg` があるときだけ作る。無いときはプレースホルダを出す。拡大表示の Viewer.js と再生の Plyr は `viewer/vendor/` に同梱する。ページは外部へ取りに行かない。

知っている本文とファイルが手元に揃っている投稿には `complete` を付ける。権限を失ったあとの `locked` や `local_only`、引き継いだ本文も、実体があれば欠けに数えない。`skipped_contents` にだけ残り、ファイルも本文も無いブロックがある投稿と、載っているファイルがディスクに無い投稿には付けない。一覧では日付の横、本文では日付とメディア数の横に出す。コンテンツごとには出さない。

タグとお気に入り数は投稿詳細 API の `tags` と `likes_count` である。お気に入り数は一覧と本文の日付の横に `★4` のような枠付きで出す。タグは本文の上に並べ、押すとそのタグで絞り込む。`metadata.json` にまだ無い投稿では出さない。

画像の一覧、グリッド、本文中の画像は長辺 480px の JPEG サムネイルである。拡大したときだけ元ファイルを表示する。`metadata.json` が無い投稿は一覧に出ない。`--no-metadata` の保存先ではビューワーを組み立てられない。`--dry-run` では `index.html` と `texts.json` を書かない。

ファンクラブフォルダだけをコピーすれば、ビューワーも一緒に移動する。`viewer/` を消しても、次回のダウンロードか `migrate` で作り直す。

## 再開と検証と移行

もう一度同じ URL を実行すると、SQLite の索引と実ファイルを見て差分だけを取る。判定に使うのは、ファイルの存在、サイズ、クエリを除いた `source_url` である。タイトルが変わってもパスは変わらない。ファイルを手動で消すと、次回取り直す。

既存ファイルのリモート側メタデータ（ETag やサイズ）まで HEAD で見るのは `--deep-check` を付けたときだけである。

```bash
uv run fantia-downloader --verify -o downloads
uv run fantia-downloader --verify https://fantia.jp/fanclubs/12345
uv run fantia-downloader --verify https://fantia.jp/posts/67890
uv run fantia-downloader --verify -o downloads -l 100
```

`--verify` はダウンロードしない。DB 上で取得済みのファイルについて、サイズと sha256 を読み直す。不一致は `corrupt` になり、次回の通常実行で取り直す。sha256 が未登録なら、その場で計算して保存する。URL を渡すとそのファンクラブまたは投稿だけを検証する。`-l` は検証件数の上限になる。Cookie は要らない。

保存先に古い `{fanclub_id}_{名前}/{post_id}_{タイトル}/` が残っているときは、先に移行する。

```bash
uv run fantia-downloader migrate -o downloads --dry-run
uv run fantia-downloader migrate -o downloads
uv run fantia-downloader migrate -o downloads --hash
```

`--hash` は移行しながら sha256 も計算する。移行後の安定レイアウトに対してビューワーも更新する。`--dry-run` では移動もビューワー更新もしない。

## 設定ファイル

繰り返し使う保存先と Cookie のパスは TOML に書く。`_session_id` 本体は書かず、ファイルパスだけを書く。

- Windows: `%APPDATA%\fantia-downloader\config.toml`
- その他: `~/.config/fantia-downloader/config.toml`

```bash
uv run fantia-downloader --init-config
```

既にファイルがあると上書きしない。別パスで作るときは `--config PATH --init-config` とする。

```toml
cookies_file = "cookies.txt"
output = "downloads"
concurrency = 2
interval = 0.5
max_pages = 500
include_thumb = false
save_metadata = true
```

相対パスは `config.toml` のあるディレクトリが基準である。`cookies_file = "cookies.txt"` は、設定ファイルと同じフォルダの `cookies.txt` を指す。コマンドの `--cookies-file cookies.txt` とは別の場所である。同じ項目を CLI でも指定したときは、CLI が優先する。キーの一覧は [設定キー](#設定キー) にある。

設定を書いたあとは URL だけで実行する。保存先をこの1回だけ変えるときは `-o` を足す。別の設定ファイルを使うときは `--config` を先頭付近に置く。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345
uv run fantia-downloader https://fantia.jp/fanclubs/12345 -o D:/other
uv run fantia-downloader --config D:/fantia/config.toml https://fantia.jp/fanclubs/12345
uv run fantia-downloader --version
```

Windows の TOML では、二重引用符の中の `\f` や `\n` が制御文字になる。UNC は `//192.168.1.10/share/fantia` と書く。バックスラッシュを使うなら単引用符の `'\\192.168.1.10\share\fantia'` にする。

NAS にメディアを置き、DB だけローカルに分けるときは `database` にローカルパスを書く。DB も NAS に置くなら `sqlite_journal_mode = "delete"` にする。WAL は SMB と相性が悪い。

## リファレンス

### コマンド

```text
fantia-downloader [オプション] [TARGET ...]
fantia-downloader migrate [オプション]
fantia-downloader --init-config
fantia-downloader --version
```

`TARGET` は次のいずれかである。

| 形式 | 意味 |
| --- | --- |
| `https://fantia.jp/fanclubs/{id}` | そのファンクラブの投稿を順に取る |
| `https://fantia.jp/fanclubs/{id}/posts` | 上と同じ |
| `https://fantia.jp/posts/{id}` | 投稿を1件取る |
| `fanclub {id}` | 互換。ファンクラブ |
| `post {id}` | 互換。投稿1件 |

`TARGET` が要るのは通常のダウンロードである。`--init-config`、`migrate`、`--verify` は URL なしでも実行できる。`--verify` に URL を渡すと、そのファンクラブまたは投稿だけを検証する。

### ダウンロードオプション

未指定の項目は、設定ファイルの値、それも無ければ括弧内の既定値を使う。

| オプション | 既定 | 説明 |
| --- | --- | --- |
| `--config PATH` | OS ごとの `config.toml` | 設定ファイル |
| `--init-config` | | サンプル設定を作って終了する。既存ファイルは上書きしない |
| `--cookies-file PATH` | [認証](#認証) の順で解決 | Netscape 形式または `_session_id` 1行。相対パスは実行時のカレントディレクトリ基準。`-` で標準入力。設定の `cookies_file` を使うときは付けない。`--cookies-from-browser` と同時には使えない |
| `--cookies-from-browser BROWSER[:PROFILE]` | | ログイン済みブラウザから `_session_id` を読む。`uv sync --extra browser` が必要 |
| `--save-cookies` | | ログイン確認後に Cookie をファイルへ保存する。`--verify` と同時には使えない |
| `-c` / `--cookie` | | 非推奨。値を直接渡す。ヘルプには出さない |
| `-o` / `--output PATH` | `downloads` | 保存先 |
| `--database PATH` | `{output}/fantia-archive.sqlite` | SQLite 索引 |
| `--concurrency N` | `2` | メディアの同時ダウンロード数。1 以上 |
| `--interval SEC` | `0.5` | リクエスト間隔（秒）。0 以上 |
| `--max-pages N` | `500` | ファンクラブ一覧のページ上限 |
| `-l` / `--limit N` | 無制限 | ファンクラブあたりの投稿数。`--verify` では検証件数 |
| `--dry-run` | | 計画だけ表示する。DB は読み取り専用。ビューワーは書かない |
| `--verify` | | 取得済みファイルのサイズと sha256 を検証する。ダウンロードしない |
| `--deep-check` | オフ | 既存ファイルにも HEAD でリモートのメタデータを確認する |
| `--include-thumb` | オフ | 投稿サムネイルも保存する |
| `--no-metadata` | | `metadata.json` を書かない。ビューワーの材料が無くなる |
| `-v` / `--verbose` | | デバッグログ |
| `--version` | | バージョンを表示して終了する |

### migrate オプション

| オプション | 説明 |
| --- | --- |
| `--config PATH` | 設定ファイル |
| `-o` / `--output PATH` | 移行する保存先。既定は設定または `downloads` |
| `--database PATH` | SQLite 索引。既定は設定または `{output}/fantia-archive.sqlite` |
| `--dry-run` | 移動せず計画だけ表示する |
| `--hash` | 移行時に sha256 を計算して DB へ書く |
| `-v` / `--verbose` | デバッグログ |

### 終了コード

| コード | 意味 |
| --- | --- |
| `0` | 完了。`--verify` で不一致が無いときも含む |
| `1` | ダウンロード失敗、検証の不一致、移行エラー、ロック取得失敗、入出力エラー |
| `2` | 認証または CSRF の失敗。Cookie の期限切れを疑う |
| `3` | 応答の構造が想定と違う。サイト仕様の変更の可能性がある |
| `130` | 中断（Ctrl+C）。中断時点までに保存できたファンクラブのビューワーは更新する |

個別の投稿が失敗しても、ファンクラブ巡回は続く。恒久エラーと再試行後の失敗は完了ログに件数が出て、終了コードは `1` になる。認証エラーと構造エラーはそこで全体を止める。

### 認証

`_session_id` は次の順で決まる。上にある指定が優先される。

1. `--cookies-from-browser` または `--cookies-file`（同時指定はエラー）
2. 環境変数 `FANTIA_COOKIES_FILE`
3. 設定の `cookies_file`
4. デフォルトの `cookies.txt`
5. 環境変数 `FANTIA_SESSION_ID`
6. `-c` / `--cookie`

```bash
# bash
export FANTIA_COOKIES_FILE=~/.config/fantia-downloader/cookies.txt

# PowerShell
$env:FANTIA_COOKIES_FILE = "$env:APPDATA\fantia-downloader\cookies.txt"
```

`FANTIA_SESSION_ID` は子プロセスや CI のログに残りやすい。常用はファイルにする。Cookie ファイルは git、共有フォルダ、クラウドの公開領域に置かない。期限が切れたらブラウザで入り直し、同じ手順で更新する。

ファイルもブラウザも付けない実行は、上の 2 以降を使う。設定の `cookies_file` がある通常の運用はこれである。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345
```

ブラウザからその場で読む。この形はファイルへ保存しない。

```bash
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-from-browser firefox
uv run fantia-downloader https://fantia.jp/fanclubs/12345 --cookies-from-browser "chrome:Profile 1" --save-cookies
```

`--save-cookies` の書き込み先は、`FANTIA_COOKIES_FILE`、設定の `cookies_file`、なければデフォルトパスである。

### 設定キー

| キー | 型 | 既定 | 説明 |
| --- | --- | --- | --- |
| `cookies_file` | 文字列 | | Cookie ファイル。相対パスは設定ファイルのディレクトリ基準 |
| `output` | 文字列 | `downloads`（CLI 側） | 保存先。UNC は `//server/share/path` |
| `database` | 文字列 | `{output}/fantia-archive.sqlite` | SQLite のパス。NAS 運用ではローカルを推奨 |
| `sqlite_journal_mode` | `wal` または `delete` | `wal` | DB を SMB 上に置くときは `delete` |
| `concurrency` | 整数 ≥ 1 | `2` | メディアの同時ダウンロード数 |
| `interval` | 数値 ≥ 0 | `0.5` | リクエスト間隔（秒） |
| `max_pages` | 整数 ≥ 1 | `500` | 一覧ページの上限 |
| `include_thumb` | 真偽値 | `false` | 投稿サムネイルも保存する |
| `save_metadata` | 真偽値 | `true` | `metadata.json` を書く |
| `hash_max_bytes` | 整数 ≥ 1 | 無制限 | このバイト数を超えるファイルは取得時の sha256 を省略する |

表に無いキーは読み飛ばす。型が違う値は起動時にエラーになる。

### ディレクトリ

```text
{output}/
  fantia-archive.sqlite
  fanclub_{fanclub_id}/
    index.html
    texts.json
    viewer/post_{post_id}.js
    viewer/thumbs/{post_id}/{stem}.jpg
    viewer/vendor/
    post_{post_id}/
      metadata.json
      {content_id}_{file_id}[_{名前}].{ext}
```

ID は数字だけである。表示名やタイトルが変わってもディレクトリ名は変わらない。`viewer/` は投稿ディレクトリではない。`migrate` はここをメディアとして登録しない。Windows が作る `Thumbs.db` と `ehthumbs.db` もメディアにせず、ビューワーにも出さない。

取得対象は次のとおりである。

| 種類 | 保存するもの |
| --- | --- |
| フォトギャラリー | 各画像。ギャラリー全体の ZIP 用 `download_uri` は取らない |
| ブログ | 本文と、本文中の画像。画像位置は `[image:{file_id}]` |
| 投稿リード | `content_id` が `post-body` の本文。`contents` の先頭に置く。画面にはこの ID を出さない |
| ファイル添付 | 画像・動画・その他。拡張子が無くても `file` カテゴリは保存する |
| サムネイル | `--include-thumb` または `include_thumb = true` のときだけ |

ブログの `comment` は Quill Delta をプレーンテキストへ畳む。それ以外の `comment` はそのまま `text` に残す。空の本文はキー自体を書かない。

### metadata.json

投稿ディレクトリに1つある。ビューワーと、権限を失ったあとの対応表の両方の材料である。

```json
{
  "post_id": "67890",
  "title": "タイトル",
  "posted_at": "2024-03-12T12:00:00.000+09:00",
  "fanclub_id": "12345",
  "fanclub_name": "ファンクラブ名",
  "tags": ["夏", "海"],
  "likes_count": 12,
  "skipped_contents": [
    {"content_id": "300", "status": "plan_only", "kind": "locked"}
  ],
  "contents": [
    {
      "content_id": "post-body",
      "category": "blog",
      "title": "",
      "visible_status": "visible",
      "kind": "visible",
      "text": "本文\n[image:9]\n続き",
      "text_source": "current",
      "files": []
    },
    {
      "content_id": "100",
      "category": "photo_gallery",
      "title": "",
      "visible_status": "visible",
      "kind": "visible",
      "files": [
        {
          "file_id": "1",
          "url": "https://example.example/100_1.jpg",
          "local_filename": "100_1.jpg",
          "relative_path": "fanclub_12345/post_67890/100_1.jpg",
          "availability": "current"
        }
      ]
    }
  ],
  "raw_keys": ["id", "title"]
}
```

`url` はクエリを除いた参照用である。署名付きのトークンは残さない。

`tags` はタグ名だけを、API の並びで重複を除いて入れる。`likes_count` は取得時点のいいね数で、画面上のお気に入り件数である。応答に整数が無いときは `null` とする。どちらも再実行のたびに上書きする。

`title_history` は、投稿タイトルが変わったときの変更前である。`contents[].revisions` は、そのコンテンツのタイトルまたは本文が変わったときの変更前である。どちらも古い順に足す。各要素の `recorded_at` は差を検知して書き込んだ時刻であり、投稿者が編集した時刻ではない。同じ値の再取得では増やさない。変更前が空のときは残さない。最新と同じスナップショットが末尾にあるときは取り除く。

`files[].availability`

| 値 | 意味 |
| --- | --- |
| `current` | 今回の応答に含まれ、保存対象になっている |
| `local_only` | 今回の応答には無いが、DB 上 `ok` かつ実ファイルがある過去取得分 |

プランをやめたあとに再実行しても、手元にあるファイルの対応表は消えない。本文は今回の応答があれば `text_source: current` で上書きする。応答に本文が無いときは、直前の `metadata.json` から `text_source: retained` として引き継ぐ。そのとき `revisions` も残す。API から消えたがファイルまたは本文が残っているコンテンツは `kind: retained` である。

`contents[].kind` は `visible`、`locked`、`expired`、`unknown`、`retained` のいずれかである。

### skipped_contents

今回 `visible` でなく、ファイルも本文も `contents` に残らなかった `post_contents` の権限ログである。ダウンロードはしない。手元に残ったファイルと本文は `contents` だけに置き、同じ ID はここへ書かない。既存ファイルを差分スキップした件数（完了ログの `skipped_existing`）とは別である。

| フィールド | 意味 |
| --- | --- |
| `content_id` | コンテンツ ID |
| `status` | API の `visible_status`。空なら `(empty)` |
| `kind` | 下表の分類 |
| `title` | API のタイトル。空なら書かない |

| kind | 意味 | status の例 |
| --- | --- | --- |
| `locked` | 既知の権限不足・非公開 | `uncatchable`, `catchable`, `invisible`, `locked`, `members_only`, `plan_only` |
| `expired` | 閲覧期限切れ | `expired` |
| `unknown` | 未対応、または status 欠落 | 新しいステータス、空文字 |

`catchable` は上位プラン向けで、応答にファイル URL は付かない。`uncatchable` と同じ権限不足として数える。

`skipped_contents` は毎回、今回の権限状態で書き直す。ファイルも本文も無いロック済み・期限切れは、ここだけに残る。期限切れでタイトルがあるものは、ビューワーの本文にコンテンツ ID とタイトルを出す。中身のファイルは出さない。件数は `contents` に無い ID だけを本文の下に出す。すでに `contents` へ入っている ID は、古い `metadata.json` でも件数に足さない。完了ログの「権限不足スキップ」「期限切れスキップ」「unknown_visibility」は API 応答の件数であり、この配列の長さとは別である。`expired` は既知の状態なので、仕様変更の警告には含めない。`unknown` が増えたら、サイト側の変更を疑う。

### 索引データベース

`fantia-archive.sqlite` が差分判定の索引である。メディアの状態は次のとおりである。

| status | 意味 |
| --- | --- |
| `ok` | 取得済み。サイズと、計算していれば sha256 を持つ |
| `failed` | 取得に失敗した |
| `partial` | 途中までしか書いていない |
| `missing` | `--verify` で実ファイルが無かった |
| `corrupt` | `--verify` でサイズまたは sha256 が一致しなかった |

`corrupt` と `missing` は次回の通常実行で取り直す。`hash_max_bytes` を超えて sha256 を省略したファイルは、`--verify` のときに計算して埋める。

同じ `output` を複数プロセスで同時に更新することはできない。ロックを取れなければ終了コード `1` で止まる。

## 仕組み

公開されたファンクラブ一括取得 API は確認していない。投稿一覧の HTML と、Web 内部 API を組み合わせている。

1. [認証](#認証) の順で `_session_id` を解決する
2. トップページから CSRF を取り、`/api/v1/me` でログインを確認する
3. `/fanclubs/{id}/posts?page=N` の HTML から投稿 ID を集める。空ページ、既出の ID、または `--max-pages` で終わる
4. `/api/v1/posts/{id}` から `post_contents` を取る。CSRF は再利用し、403 のときだけ取り直して1回再試行する
5. 安定 ID のパスへ保存し、SQLite にパス・サイズ・sha256 を記録する
6. `metadata.json` を書き、最後にそのファンクラブの `index.html` と `texts.json` を作り直す

中断しても、そこまでに保存したファンクラブのビューワーは更新する。

## 注意

- 非公式の自動化ツールである。Fantia の利用規約で許可されていない可能性がある。アカウント制限などのリスクを理解したうえで、自己責任で使うこと
- 非公開の Web 内部 API に依存している。仕様が変わると動かなくなる
- 取得できるのは、そのアカウントで見られるコンテンツだけである
- 利用規約と著作権を守ること。ダウンロードしたファイルを再配布しないこと
- 間隔と同時接続を極端に上げないこと。既定は 0.5 秒間隔、同時 2 本である
