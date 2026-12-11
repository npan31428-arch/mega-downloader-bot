# MEGA Downloader Telegram Bot

Python + Aiogram webhook bot for publicly accessible MEGA file/folder links.
Large files are split into 45 MiB Telegram documents.

## Important Render Free limitations

This is a hobby/best-effort deployment, not reliable large-file hosting:
- Render Free web services spin down after 15 minutes without inbound traffic.
- Free services have ephemeral storage; local files are lost on restart, redeploy, or spin-down.
- Render may restart a free service at any time.
- Telegram's standard Bot API upload limit is 50 MB per document.
- A download task runs in process memory and is not durable. A restart interrupts it.
- `MAX_DOWNLOAD_MB=1800` is only an application guard, NOT a guarantee that Render has enough disk space.
- Large folder downloads can exceed available disk space and memory/time limits.
- A free Render web service is not a free background worker and cannot provide guaranteed 24/7 processing.

For reliable multi-GB transfers, use a VPS or paid Render worker with persistent storage.

## Deploy to Render

1. Create a GitHub repository, for example `mega-downloader-bot`.
2. Upload all files in this folder to the repository root.
3. In Render, choose **New + → Blueprint** and connect the GitHub repository.
   Alternatively choose **New + → Web Service**, select the repo, and choose Docker.
4. Choose the **Free** instance plan.
5. Add environment variables:
   - `BOT_TOKEN`: token from @BotFather
   - `WEBHOOK_SECRET`: a random string of at least 32 characters using letters/numbers/underscores
   - `MAX_DOWNLOAD_MB`: `1800` (lower this if storage is insufficient)
6. Deploy. Render supplies `RENDER_EXTERNAL_URL` automatically.
7. Open `https://YOUR-SERVICE.onrender.com/`. It should return JSON with `"status":"ok"`.
8. Open your Telegram bot and send `/start`.

## Local run

Install Docker and run:

```bash
docker build -t mega-downloader-bot .
docker run --rm -p 10000:10000 \
  -e BOT_TOKEN="YOUR_TOKEN" \
  -e WEBHOOK_SECRET="YOUR_RANDOM_SECRET" \
  -e RENDER_EXTERNAL_URL="https://YOUR_PUBLIC_HTTPS_URL" \
  mega-downloader-bot
```

A publicly reachable HTTPS URL is required for Telegram webhooks.

## Splitting and reconstruction

Parts are named like:

`original.iso.part001-of-005`

Windows CMD (run in the directory containing the parts):

```bat
copy /b "original.iso.part001-of-005"+"original.iso.part002-of-005"+"original.iso.part003-of-005" "original.iso"
```

Use every part in exact numerical order. For many parts, create a `.bat` file with the same `copy /b` command and all parts.

Linux/macOS:

```bash
cat original.iso.part*-of-* > original.iso
```

Only use public links and content you have permission to download and redistribute.
