# Share Movies & TV Shows (Trakt.tv -> Auto-Updating Web Page)

Automatically exports **all** movies and TV shows (both **completed** and **in progress**) from your **Trakt.tv** account into a clean, searchable, mobile-friendly web page that you can share with friends using one permanent link.

Whenever you mark a movie or episode in your Android app (**TVST / Moviebase / SeriesGuide**, etc.), it syncs to Trakt.tv, and **GitHub Actions automatically refreshes your live web page every 6 hours** (or anytime you click **Run workflow**). Friends who already have your link will always see your latest list.

## Features

- **Full History (No 25-Item Limit)**: built-in Trakt OAuth Device Login + automatic token refresh so you get **100% of your watch history** going back all years (Trakt caps unauthenticated public calls at 25 items via `X-Visitor-Depth: 25`).
- **Zero dependencies**: pure Python 3 standard library (`generate.py`).
- **Movies + TV Shows**: shows exact TV show progress (`watched / aired` episodes, progress bar, latest episode like `S02E05`, and **In Progress** vs **Completed / Caught Up** badges).
- **Direct Links on Every Title**:
  - **IMDb** (direct title page via IMDb ID)
  - **Trakt.tv** (direct movie/show page)
  - **JustWatch** (where to stream — includes a live country selector on the page so friends in any country see local streaming options)
  - **Rotten Tomatoes** (quick search link)
- **Interactive UI**: instant search, category tabs (*All, Movies, All TV Shows, In Progress, Completed Shows*), genre filter, sorting (*Recently Watched, Title, Year, My Rating, Trakt Score, Progress %*), Card vs. Table view toggle, and Dark/Light theme.
- **Optional Posters**: add a free `TMDB_API_KEY` if you also want movie/TV show posters on each card.

---

## Step 1: Get Your Free Trakt Client ID (1 minute)

1. Go to [developer.trakt.tv](https://developer.trakt.tv/) and create an app:
   - **Name**: `My Shared Watchlist`
   - **Redirect URI**: `urn:ietf:wg:oauth:2.0:oob`
2. Copy your **Client ID** *(modern Trakt PKCE apps do not need a Client Secret)*.

---

## Step 2: Sign In Once & Run Locally on Windows

1. Copy `.env.example` to `.env` (or edit your existing `.env`) and fill in:
   ```env
   TRAKT_USERNAME=your_actual_trakt_username
   TRAKT_CLIENT_ID=your_trakt_client_id
   ```
2. Double-click **`login_trakt.bat`** (or run `python generate.py --login`):
   - It opens `https://auth.trakt.tv/activate` and displays a short code.
   - Enter the code on Trakt and click **Yes**.
   - Your tokens are saved locally in `.trakt_tokens.json` (gitignored) and your **complete watch history** opens immediately at `docs/index.html`!
3. After that one-time login, double-click **`run_local.bat`** anytime to refresh — tokens refresh automatically!

---

## Step 3: Publish to GitHub Pages with Auto-Updates

1. Create a new **Public** repository on [GitHub](https://github.com/new) (e.g. `my-watched-list`).
2. Push this folder to GitHub:
   ```powershell
   git init
   git branch -M main
   git add .
   git commit -m "Initial Trakt watchlist generator"
   git remote add origin https://github.com/<YOUR-GITHUB-USER>/<YOUR-REPO>.git
   git push -u origin main
   ```
3. Add **Repository Secrets** under **Settings -> Secrets and variables -> Actions -> Secrets**:
   - `TRAKT_USERNAME`: your Trakt username
   - `TRAKT_CLIENT_ID`: your Trakt Client ID
   - `TRAKT_REFRESH_TOKEN`: copy the `refresh_token` value from your local `.trakt_tokens.json` (created by Step 2)
   - `GH_PAT`: a fine-grained GitHub Personal Access Token for this single repository with **Secrets: Read and write** permission (this lets GitHub Actions save Trakt's rotated `refresh_token` automatically on every sync so it stays logged in forever!)
   - *(Optional)* `DEFAULT_VIEW`: `table`, `table_img`, `card_row`, or `cards` (can be set in either **Secrets** or **Variables** to switch the default layout without making a commit; defaults to `table`)
   - *(Optional)* `TMDB_API_KEY`: free [TMDB v3 API key or v4 Read Access Token](https://www.themoviedb.org/settings/api) for movie/show posters (required for real images in `Table + Img` and cards)
4. *(Optional)* Under the **Variables** tab, add:
   - `SITE_TITLE` (e.g. `Cici's Movies & TV Shows`)
   - `JUSTWATCH_COUNTRY` (e.g. `ro`, `us`, `uk`, `de`, `fr`, `es`, `it`, `ca`, `au`, `nl`)
5. Enable **GitHub Pages**:
   - Go to **Settings -> Pages -> Build and deployment -> Source** -> select **GitHub Actions**.
6. Run the first sync:
   - Go to the **Actions** tab -> **Sync Trakt & Deploy GitHub Pages** -> **Run workflow**.
   - Your permanent shareable link (`https://<YOUR-GITHUB-USER>.github.io/<YOUR-REPO>/`) will update automatically every 6 hours!
