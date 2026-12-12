# Render.com Deployment Guide for MCQ OMR System

This guide walks you through deploying the MCQ OMR FastAPI backend on **Render.com** (free tier) with **MongoDB Atlas** (free M0 cluster) and **Cloudinary** (free 25GB storage/bandwidth) for PDF/PNG/JPG file handling.

## Architecture (All Free)

| Component | Service | Free Tier |
|-----------|---------|-----------|
| Backend API | Render.com | Free web service (512MB RAM, spins down after 15 min inactivity) |
| Database | MongoDB Atlas | M0 Shared Cluster (512MB storage) |
| File Storage | Cloudinary | Free tier (25 credits/month) |
| Frontend | Served by FastAPI (EJS template) | Included in backend |

---

## Step 1: Prepare Your Repository

Make sure your code is pushed to GitHub (or GitLab). Render connects directly to your repo.

Required files in your repo:
```
backend/
  app/
    main.py
    config.py          <-- updated for Render
    database.py        <-- updated for Atlas TLS
    api/
      omr_routes.py    <-- updated for cloud storage
    omr/
      sheet_detector.py
      answer_recognizer.py
    templates/
      index.ejs
  requirements.txt     <-- includes boto3
  Dockerfile           <-- existing, works on Render
  .env.example         <-- production template
render.yaml            <-- Render service definition
RENDER_DEPLOY.md       <-- this file
```

---

## Step 2: Set Up MongoDB Atlas (Free)

1. Go to [cloud.mongodb.com](https://cloud.mongodb.com) and create a free account.
2. Create a **Shared Cluster (M0)** — it's free forever.
3. Create a database user (username + password).
4. Go to **Network Access** → **Add IP Address** → `0.0.0.0/0` (allow all, needed for Render).
5. Get your connection string:
   ```
   mongodb+srv://<user>:<password>@<cluster>.mongodb.net/omr_system?retryWrites=true&w=majority
   ```

---

## Step 3: Set Up Cloudinary (Free Tier - PDF & Images)

1. Go to [console.cloudinary.com](https://console.cloudinary.com) and create a free account.
2. From the **Dashboard**, copy:
   - **Cloud Name** (`CLOUDINARY_CLOUD_NAME`)
   - **API Key** (`CLOUDINARY_API_KEY`)
   - **API Secret** (`CLOUDINARY_API_SECRET`)
3. **Required for PDF files on Free accounts:**
   - Go to **Settings** (gear icon) → **Security**.
   - Check **"Allow delivery of PDF and ZIP files"** and click **Save**.
   *(Without this setting, Cloudinary blocks downloading uploaded PDFs for OMR processing.)*

> If you don't want to use Cloudinary, skip the `CLOUDINARY_*` variables. Files will be stored in `/tmp` (ephemeral — lost on restart).

---

## Step 4: Deploy on Render.com

1. Go to [dashboard.render.com](https://dashboard.render.com).
2. Click **New** → **Web Service**.
3. Connect your GitHub repository.
4. Select the `mcqOMR` repo.
5. Configure:
   - **Runtime**: Docker
   - **Root Directory**: `backend`
   - **Dockerfile Path**: `Dockerfile`
   - **Service Name**: `mcq-omr-backend`
6. Click **Advanced** → add the following environment variables:

| Key | Value |
|-----|-------|
| `MONGO_URI` | Your Atlas connection string |
| `DB_NAME` | `omr_system` |
| `STORAGE_DIR` | `/tmp` |
| `CORS_ORIGINS` | `["https://mcq-omr-backend.onrender.com"]` |
| `MAX_UPLOAD_SIZE_MB` | `10` |
| `CLOUDINARY_CLOUD_NAME` | Your Cloudinary Cloud Name |
| `CLOUDINARY_API_KEY` | Your Cloudinary API Key |
| `CLOUDINARY_API_SECRET` | Your Cloudinary API Secret |
| `CLOUDINARY_FOLDER` | `omr-uploads` |

7. Click **Create Web Service**.

Render will build the Docker image and deploy. Your app will be available at:
```
https://mcq-omr-backend.onrender.com
```

---

## Step 5: Verify Deployment

Test the health endpoint:
```bash
curl https://mcq-omr-backend.onrender.com/health
```

Expected response:
```json
{"status": "healthy", "template": "multigraphics_100q_v1"}
```

Open the frontend:
```
https://mcq-omr-backend.onrender.com/
```

---

## Step 6: Upload a Test File

1. Open the frontend URL in your browser.
2. Upload a PDF or PNG OMR sheet (max 10 MB on free tier).
3. The file goes to Cloudflare R2, gets processed by OpenCV/PyMuPDF, results saved to MongoDB Atlas.

---

## Important Limitations (Free Tier)

| Limitation | Impact |
|------------|--------|
| Render spins down after 15 min inactivity | First request after sleep takes ~30 seconds (cold start) |
| 512 MB RAM | Keep PDFs small (few pages). Large multi-page PDFs may cause OOM. |
| Max upload 10 MB | Set `MAX_UPLOAD_SIZE_MB=10` to avoid memory issues. |
| No persistent disk | Files stored in R2, not on Render. Results in MongoDB Atlas. |
| Background tasks may be interrupted | OMR processing runs synchronously within the request. Long PDFs may timeout. |
| 10 min max request timeout | Very large PDFs could timeout. Split into smaller files if needed. |

---

## Troubleshooting

### App fails to start
Check Render logs for:
- Missing `MONGO_URI` environment variable
- Invalid MongoDB Atlas credentials
- Missing `S3_*` variables (if using R2)

### Upload fails
- Ensure `S3_BUCKET_NAME` exists in Cloudflare R2
- Check R2 API token has write permissions
- Keep file size under `MAX_UPLOAD_SIZE_MB`

### PDF processing fails
- Render free tier has 512MB RAM. Large PDFs with many pages may cause OOM.
- Reduce `MAX_UPLOAD_SIZE_MB` to 5 or less.
- Use smaller PDFs (1-3 pages).

### CORS errors
- Make sure `CORS_ORIGINS` includes your Render URL: `https://mcq-omr-backend.onrender.com`
- The EJS template calls `location.origin` which matches the Render domain.

---

## Alternative: No Cloud Storage (Simpler)

If you don't want to set up Cloudflare R2:

1. Remove `S3_*` environment variables from Render.
2. The app falls back to `/tmp` storage on Render.
3. **Files are lost on every restart/redeploy** — only results in MongoDB persist.
4. This works for testing but not for production use.