#!/Users/matvey/.agents/telegram/venv/bin/python3
"""Telegram CLI поверх сессии, извлечённой из Telegram Desktop (tdata).

Использование:
  tg me                              — кто я (проверка сессии и сети)
  tg sessions                        — список сконвертированных сессий
  tg dialogs [--limit N]             — последние диалоги
  tg history <peer> [--limit N]      — история чата (peer: @username, id, или номер телефона)
  tg send <peer> <текст>             — отправить сообщение

Сеть: по умолчанию используется локальный MTProto-прокси TG WS Proxy (127.0.0.1:1443).
Переопределить: export TG_PROXY=socks5://127.0.0.1:1080   # host:port:user:pass
Отключить прокси (прямое подключение): export TG_DIRECT=1

  tg dump <peer> <outfile> [--limit N]   — выгрузить историю чата в текстовый файл
                                         (по умолчанию — всё, от старых к новым)

Сессии: ~/.tg-bridge/sessions/*.session (одна на каждый аккаунт Desktop).
По умолчанию — первый .session по алфавиту; переопределить: export TG_SESSION=<имя_файла>
"""
import argparse
import asyncio
import glob
import os
import sys
from pathlib import Path

SESSIONS_DIR = Path.home() / ".tg-bridge" / "sessions"
# Публичные креденшелы Telegram Desktop (api_id=2040) — та же пара, что в TGConvertor.
API_ID = 2040
API_HASH = "b18441a1ff607e10a989aa8902a82876"


def pick_session() -> str:
    explicit = os.environ.get("TG_SESSION")
    if explicit:
        f = SESSIONS_DIR / explicit
        if not f.exists():
            sys.exit(f"нет такой сессии: {f}")
        return str(f)
    files = sorted(glob.glob(str(SESSIONS_DIR / "*.session")))
    if not files:
        sys.exit(f"нет сессий в {SESSIONS_DIR}")
    return files[0]


def make_client(session_path: str):
    from telethon import TelegramClient
    proxy = os.environ.get("TG_PROXY")
    if not proxy and not os.environ.get("TG_DIRECT"):
        # Локальный TG WS Proxy (mtproto, secret из его config.json)
        proxy = "mtproxy://127.0.0.1:1443:495400862288ce9e3f013fcc976589c1"
    kwargs = {}
    if proxy:
        scheme, _, rest = proxy.partition("://")
        parts = rest.split(":")
        if scheme == "mtproxy":
            host, port, secret = parts[0], int(parts[1]), parts[2]
            from telethon.network import connection
            kwargs["connection"] = connection.ConnectionTcpMTProxyAbridged
            kwargs["proxy"] = (host, port, secret)
        else:
            import python_socks.async_.asyncio as ps
            rdns = True
            if scheme in ("socks5", "socks5h"):
                ptype = ps.ProxyType.SOCKS5
            elif scheme == "socks4":
                ptype = ps.ProxyType.SOCKS4
            elif scheme in ("http", "https"):
                ptype = ps.ProxyType.HTTP
            else:
                sys.exit(f"неизвестная схема прокси: {scheme}")
            host, port = parts[0], int(parts[1])
            username = parts[2] if len(parts) > 2 else None
            password = parts[3] if len(parts) > 3 else None
            kwargs["proxy"] = dict(
                proxy_type=ptype, host=host, port=port,
                username=username, password=password, rdns=rdns,
            )
    return TelegramClient(session_path, API_ID, API_HASH, **kwargs)


def fmt_dialog(d):
    t = d.dialog
    name = getattr(d, "name", None) or str(getattr(t, "id", "?"))
    last = (d.message.message[:60].replace("\n", " ") + "…") if d.message and len(d.message.message) > 60 else (d.message.message if d.message else "")
    unread = f" (+{t.unread_count})" if getattr(t, "unread_count", 0) else ""
    return f"{name}{unread}: {last}"


async def main() -> None:
    ap = argparse.ArgumentParser(prog="tg")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("me")
    sub.add_parser("sessions")

    p = sub.add_parser("dialogs")
    p.add_argument("--limit", type=int, default=30)

    p = sub.add_parser("history")
    p.add_argument("peer")
    p.add_argument("--limit", type=int, default=30)

    p = sub.add_parser("send")
    p.add_argument("peer")
    p.add_argument("text")

    p = sub.add_parser("dump")
    p.add_argument("peer")
    p.add_argument("outfile")
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--min-id", type=int, default=0,
                   help="выгружать сообщения с id > min-id (догрузка)")

    args = ap.parse_args()

    if args.cmd == "sessions":
        files = sorted(SESSIONS_DIR.glob("*.session"))
        if not files:
            sys.exit(f"нет сессий в {SESSIONS_DIR}")
        for f in files:
            print(f.name)
        return

    session = pick_session()
    client = make_client(session)
    await client.connect()
    if not await client.is_user_authorized():
        sys.exit("сессия не авторизована (проверь tdata или обнови сессию)")

    try:
        if args.cmd == "me":
            me = await client.get_me()
            print(f"session={Path(session).name}")
            print(f"id={me.id} phone=+{me.phone} username=@{me.username} name={me.first_name} {me.last_name or ''}")
        elif args.cmd == "dialogs":
            async for d in client.iter_dialogs(limit=args.limit):
                print(fmt_dialog(d))
        elif args.cmd == "history":
            ent = await client.get_entity(args.peer)
            async for m in client.iter_messages(ent, limit=args.limit):
                who = "Я" if m.out else (m.sender_id or "?")
                text = (m.message or "").replace("\n", " ")
                print(f"[{m.date:%Y-%m-%d %H:%M}] {who}: {text[:200]}")
        elif args.cmd == "send":
            ent = await client.get_entity(args.peer)
            await client.send_message(ent, args.text)
            print("отправлено")
        elif args.cmd == "dump":
            try:
                ent = await client.get_entity(args.peer)
            except ValueError:
                ent = None
                async for d in client.iter_dialogs():
                    if args.peer.lower() in d.name.lower():
                        ent = d.entity
                        print(f"peer найден по названию: {d.name}")
                        break
                if ent is None:
                    sys.exit(f"не найдено: {args.peer!r}")
            users = {}
            n = 0
            with open(args.outfile, "a" if args.min_id else "w", encoding="utf-8") as fh:
                async for m in client.iter_messages(ent, limit=args.limit, reverse=True,
                                                    min_id=args.min_id):
                    sid = m.sender_id or 0
                    if sid not in users:
                        s = m.sender
                        if s is None:
                            name = f"id{sid}"
                        elif getattr(s, "username", None):
                            name = f"@{s.username}"
                        else:
                            name = getattr(s, "first_name", None) or f"id{sid}"
                        users[sid] = name
                    text = (m.message or "").replace("\n", " ").strip()
                    if not text and m.media:
                        text = f"[{type(m.media).__name__}]"
                    if not text:
                        continue
                    fh.write(f"[{m.id}|{m.date:%Y-%m-%d %H:%M}] {users[sid]}: {text}\n")
                    n += 1
                    if n % 2000 == 0:
                        print(f"...{n}", flush=True)
            print(f"готово: {n} сообщений -> {args.outfile}")
    finally:
        await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
