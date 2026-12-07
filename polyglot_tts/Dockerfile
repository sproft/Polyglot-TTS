# Polyglot TTS uses the Python standard library only, so nothing is installed.
FROM python:3.13-alpine

ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY polyglot_tts.py /app/polyglot_tts.py

CMD ["python3", "/app/polyglot_tts.py", "--options", "/data/options.json"]
