"""A local mailbox for development: accepts SMTP on localhost and prints each message. Delivers nothing, stores nothing.

    python scripts/dev_mailbox.py            # then set in .env:
    SMTP_HOST=host.docker.internal  SMTP_PORT=1025  SMTP_TLS=none  MAIL_FROM=EIAOP <no-reply@example.com>
"""

import asyncio
import sys
from email import message_from_bytes
from email.policy import default


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    async def say(line: str) -> None:
        writer.write(line.encode() + b"\r\n")
        await writer.drain()

    await say("220 dev mailbox")
    while line := await reader.readline():
        cmd = line.decode(errors="replace").strip().upper()
        if cmd == "DATA":
            await say("354 end with .")
            body = bytearray()
            while (part := await reader.readline()) not in (b".\r\n", b""):
                body += part[1:] if part.startswith(b"..") else part
            m = message_from_bytes(bytes(body), policy=default)
            print(f"\n--- to {m['To']}: {m['Subject']}\n{m.get_content()}", flush=True)
            await say("250 accepted")
        elif cmd == "QUIT":
            await say("221 bye")
            break
        else:
            await say("250 ok")
    writer.close()


async def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 1025
    server = await asyncio.start_server(handle, "127.0.0.1", port)
    print(f"mailbox on 127.0.0.1:{port}", flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
