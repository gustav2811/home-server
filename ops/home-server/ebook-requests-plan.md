# Ebook requests for the Kindle Paperwhite

**Status:** Deferred as of 2026-11-10.

Give the household a private page for finding and requesting ebooks, similar to Seerr for movies and TV. Keep the ebook library on the Lenovo and deliver selected books to the Kindle Paperwhite.

1. **Shelfmark** runs in Docker Compose and provides title and author search plus a request queue. Give each reader their own account and start with manual approval. Catalog results can include books that the configured sources cannot supply. [Shelfmark](https://github.com/calibrain/shelfmark)
2. **Calibre-Web Automated** imports approved DRM-free EPUBs from a staging folder into a separate ebook library on the Lenovo. Use its browser bookshelf to browse and send books. [Calibre-Web Automated](https://github.com/crocodilestick/Calibre-Web-Automated)
3. **Send to Kindle** delivers an EPUB after the reader approves the sending email address in their Amazon account. Start with manual delivery and consider automatic delivery after the first test. [Send to Kindle](https://www.amazon.com/sendtokindle) · [Approved senders](https://digprjsurvey.amazon.com/csad/help/node/GX9XLEVV8G4DB28H)

First test one authorized EPUB directly through Send to Kindle. Then verify a Shelfmark request, approval, Calibre import, and delivery to the Paperwhite. Choose the book sources and library paths when picking this back up. qBittorrent is optional and depends on the source chosen.
