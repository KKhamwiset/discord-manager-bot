FROM python:3.13-slim


WORKDIR /app


# libglib2.0-0 is for opencv-python-headless (OCR engine): its wheel dynamically links
# libgthread-2.0, which python:3.13-slim doesn't ship by default (not verified by an actual
# build in this environment -- Docker wasn't running -- but this is a well-known requirement
# for opencv-python-headless on slim/minimal Debian base images).
RUN apt-get update && apt-get install -y libkrb5-3 libgssapi-krb5-2 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8080

# Start Command
CMD ["python", "main.py"] 
