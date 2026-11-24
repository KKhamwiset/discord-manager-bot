FROM python:3.13-slim


WORKDIR /app


# libglib2.0-0 is for opencv-python-headless (OCR engine): its wheel dynamically links
# libgthread-2.0, which python:3.13-slim doesn't ship by default (not verified by an actual
# build in this environment -- Docker wasn't running -- but this is a well-known requirement
# for opencv-python-headless on slim/minimal Debian base images).
RUN apt-get update && apt-get install -y wget libkrb5-3 libgssapi-krb5-2 libglib2.0-0

#  Download MongoDB Database Tools
RUN wget https://fastdl.mongodb.org/tools/db/mongodb-database-tools-debian10-x86_64-100.9.4.tgz && \
    # Extract and move mongoexport to /usr/local/bin
    tar -zxvf mongodb-database-tools-debian10-x86_64-100.9.4.tgz && \
    mv mongodb-database-tools-debian10-x86_64-100.9.4/bin/mongoexport /usr/local/bin/mongoexport && \
    # Clean up
    rm -rf mongodb-database-tools-*


COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8080

# Start Command
CMD ["python", "main.py"] 
