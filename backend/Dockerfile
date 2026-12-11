FROM python:3.12-slim

WORKDIR /app

# System dependencies required by OpenCV (headless)
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY . .

EXPOSE 8000

# Start FastAPI (handles MongoDB Atlas connection at runtime via app code)
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]