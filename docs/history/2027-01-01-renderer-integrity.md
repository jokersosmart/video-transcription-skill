# 2027-01-01｜本機逐字稿渲染完整性

## 目的、證據及決策

- 原始基準：`3b0e68beaff0b1613b14d1e2d0c06786cf4a799a`，10 個 Git blob 原文逐一比對。
- 規格來源：`SKILL.md`「Verbatim and correction policy」「Output contract」、README「逐字稿渲染／支援的逐字稿輸入格式」。
- #19 證據：原始渲染器直接覆寫固定輸出檔名，可能經由同一路徑、符號連結及硬連結破壞原稿；英文連續全文的空字串串接會把 `ship` 與 `now` 變成 `shipnow`；數字字幕及 NOTE 正文被跳過，VTT 的短時間碼和 metadata 無法正確區分，錯誤 JSON 被當成文字。
- #31 約束：只修本機既有 renderer，不改媒體取得、音訊解碼、STT、安裝、外部服務或原始逐字稿，不改內部原始資料。既有文字空白正規化保留；不聲稱完整 WebVTT 標準驗證器。
- 決策：先分辨字幕區塊，再處理正文；有錯的格式和時間區間不當作成功輸出；兩個正常檔名才可發佈。先暫存兩份輸出再逐份替換。不允許固定輸出名稱與原始檔／來源檔混用。

## 可重現驗收（#29、#42）

在 Python 3.12.16 的隔離 Linux checkout，使用合成文字，不存取任何外部媒體：

```sh
python tests/test_skill.py
python tests/test_renderer_integrity.py
```

- 舊有 CLI 測試 4/4 仍通過。
- 新增 24 個 unittest 方法（其中 1 個方法含 6 個 timing subtests，共 29 個 CLI 情境）；原始程式有 26 個 failure reports（含 subtest），候選 24/24 方法、29/29 情境通過。所有新測試比對原稿 bytes，拒絕情境也比對既有輸出 bytes。
- 獨立相容性試驗 9 個合成 fixture × 原始及候選，共 18 次 CLI：9/9 純文字 bytes 相同；8/8 單段 Markdown bytes 相同，第 9 份 Markdown 只有修正 `Firstsecond` 為 `First second` 的預期差異；18/18 原稿 SHA-256 不變。
- 正常輸出再產生、原格式時間碼、說話者、巢狀 JSON 和無時間碼原文皆有正向控制。

## 尚未宣稱的能力

未驗 Windows 實體檔案系統、Python 3.9/3.10/3.11、真實 STT/媒體、惡意並行目錄換手、完整 VTT cue markup、所有供應商 JSON schema 或檔案 ACL 保持。兩次 rename 不是同一交易，第二次失敗可能留第一份新版；程式回傳失敗而不是聲稱成功。既有明確成功檔案可依操作規格重新渲染；不更改原始逐字稿。

## 獨立複核

另從 10 個遠端 Git blob 重建乾淨基準，獨立 CLI 12 個情境（另含標準 VTT、原輸出同名、硬連結、符號連結、數字 SRT、英文跨段、錯誤 JSON、布林／負時間、無時間碼及一般 JSON）由 4/12 → 12/12；候選 12/12 的原稿 bytes 逐次相同（基準有三個覆寫案例），舊有四項與新增 24 個方法均實測通過。保留複合 JSON 容器／異常格式及跨程序競爭條件的局限，不把合成測試當真實轉錄準確率。
