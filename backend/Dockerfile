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

# Copy entrypoint script outside the bind-mounted /app directory so it is
# always available from the image (the ./backend:/app volume overlay hides
# anything placed under /app at runtime).
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

EXPOSE 8000

# Wait for MongoDB, then start FastAPI
CMD ["sh", "/usr/local/bin/docker-entrypoint.sh"]