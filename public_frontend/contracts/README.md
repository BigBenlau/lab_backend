# 公開 API 契約

執行中的契約為 **8.0.0**，以主專案 [public-openapi.json](../../docs/public-openapi.json) 為準。`public-api.d.ts` 由 `scripts/sync_contracts.py` 生成，請勿手改。

[公開 API 文件](../../docs/PUBLIC_API.md) 列出四個 GET 的輸入、輸出與合成範例。頁面程式 `dist/api.js` 使用這些回應，不載入初始化 JSON。

`models.ts` 從生成型別組合四個頁面的回應。`example.ts` 和 `example.json` 使用 SQLite11 的公開格式。`home`、`people`、`detail`、`publications` 分別代表一次 GET 的結果，不是整站 API。

在專案根目錄執行 `node public_frontend/contracts/check.mjs` 可核對範例、署名、關聯和頁面資料。修改 TypeScript 範例後才加 `--write` 同步 JSON。

舊初始化格式的合成樣例與原有檢查已移至 [tests/legacy_source](../../tests/legacy_source)。[回歸測試](../../tests/test_sqlite11_api.py)會將樣例交給首次轉換工具，寫入暫存 SQLite11 資料庫，再逐項比對四個公開 API 的回應。這些測試檔不加入映像。
