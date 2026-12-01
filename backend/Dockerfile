FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements.lock .
RUN pip install --no-compile -r requirements.lock
RUN useradd --uid 10001 --create-home eiaop && mkdir -p /app/var && chown eiaop /app/var
COPY --chown=eiaop . .
USER eiaop
EXPOSE 8410
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8410", "--proxy-headers"]
