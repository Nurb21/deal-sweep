# Deal sweep

Checks deal sites for your items and compares prices to CamelCamelCamel history. Runs on GitHub every 3 hours.

## One-time setup
1. Repo **Settings > Pages**: Source = *Deploy from a branch*, Branch = `main`, Folder = `/docs`. Your dashboard is then at `https://<your-username>.github.io/<repo-name>/`.
2. **Actions** tab > *Deal sweep* > **Run workflow** to do the first sweep.

## Day to day
Edit `config.json` right on GitHub (pencil icon, works on a phone):
- **Sites:** add, remove, or set `"enabled": false`. A URL with `{query}` is searched per item; without it, the page/feed is read and matched against all items. Types: `rss`, `shopify`, `html` (html needs `item_selector`).
- **Items:** `"query"`, `"max_price"`, `"min_discount_vs_low"` (0.05 = within 5% of the CamelCamelCamel low).
- **Schedule:** edit the `cron` line in `.github/workflows/sweep.yml`.

If a run shows `fetch failed` for a site in the Actions log, that site may be blocking GitHub's servers or have changed its layout.
