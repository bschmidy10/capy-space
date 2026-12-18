# Capy Space website

A single static page: `index.html`, `style.css` and the screenshots in `images/`. It loads nothing from other
sites (no fonts, scripts or analytics), and the download buttons link to the files on the latest GitHub release,
so it needs no update when a new version ships.

Preview it by opening `index.html` in a browser.

## Publishing

`.github/workflows/site.yml` publishes this folder to GitHub Pages, and only when run by hand:

1. In the repository's **Settings › Pages**, set **Source** to **GitHub Actions**.
2. In **Actions › Website**, choose **Run workflow**.

The site appears at `https://bschmidy10.github.io/capy-space/`. To use your own domain, add it in Settings › Pages.

## Screenshots

The screenshots are 1280 × 800 WebP images of the app with sample data. Replace a file in `images/` with one of the
same name to update it.
