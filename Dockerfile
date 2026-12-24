# The dedicated Dokku app of the read-only pilot (issue #70): the CLI with its
# Floodgate, and nothing else. Only the package is copied in, so neither a
# checkout's .env nor a session can end up in the image. The session lives
# outside it, at TG_SESSION (app.json), on a Dokku storage mount.
FROM python:3.13-slim

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir '.[floodgate]'

# One process, the read interface. It listens on $PORT (5000 unless the
# platform hands over another) and does not start without
# TELETHON_CLI_READ_TOKEN and TELETHON_CLI_READ_CHAT.
EXPOSE 5000
CMD ["python", "-m", "telethon_cli.readonly"]
