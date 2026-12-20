import csv
import io
import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from uuid import uuid4

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from redis import Redis, RedisError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from planner import Job, Settings, compare, generate
from storage import (Backup, Entry, Session, User, backup, encode, log, now,
                     read_catalog, recover, save, setup, sha)

sessions = Redis(port=56386, password=os.environ["CACHE_PASSWORD"], decode_responses=True,
                 socket_timeout=3)
hasher = PasswordHasher()


@asynccontextmanager
async def startup(app):
    setup()
    yield


app = FastAPI(lifespan=startup, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
app.mount("/static", StaticFiles(directory="static"))


@app.get("/")
def index():
    return FileResponse("static/index.html")


@app.exception_handler(RequestValidationError)
async def bad_request(request, error):
    return JSONResponse({"detail": "Проверьте логин, пароль и формат запроса"}, 422)


@app.exception_handler(RedisError)
@app.exception_handler(SQLAlchemyError)
async def unavailable(request, error):
    return JSONResponse({"detail": "Хранилище недоступно. Проверьте контейнеры и повторите вход."}, 503)


class Credentials(BaseModel):
    name: str = Field(pattern=r"^[a-zA-Zа-яА-ЯёЁ0-9._-]{3,48}$")
    password: str = Field(min_length=8, max_length=128)


@app.post("/auth/{action}")
def auth(action: str, data: Credentials, response: Response):
    with Session.begin() as db:
        if action == "register":
            read_catalog(db)
            if db.scalar(select(User).where(User.name == data.name)):
                raise HTTPException(409, "Логин занят")
            role = "viewer" if db.scalar(select(User.id).limit(1)) else "admin"
            user = User(name=data.name, password=hasher.hash(data.password), role=role)
            db.add(user)
            db.flush()
            log(db, user.name, "Регистрация")
        elif action == "login":
            user = db.scalar(select(User).where(User.name == data.name))
            try:
                if not user or not hasher.verify(user.password, data.password):
                    raise HTTPException(401, "Неверный логин или пароль")
            except VerifyMismatchError:
                raise HTTPException(401, "Неверный логин или пароль")
            log(db, user.name, "Вход")
        else:
            raise HTTPException(404, "Неизвестное действие")
    token = secrets.token_urlsafe(32)
    sessions.setex("session:" + token, 28800, user.id)
    response.set_cookie("session", token, httponly=True, samesite="strict", max_age=28800)
    return {"ok": True}


@app.post("/logout")
def logout(request: Request, response: Response):
    sessions.delete("session:" + request.cookies.get("session", ""))
    response.delete_cookie("session")
    return {"ok": True}


class Rules(BaseModel):
    model_config = {"allow_inf_nan": False}
    manual: int = Field(ge=1, le=3650)
    csv: int = Field(ge=1, le=3650)
    generated: int = Field(ge=1, le=3650)
    dark: int = Field(ge=1, le=3650)
    price: float = Field(ge=0, le=100000)
    power: float = Field(ge=0, le=100000)


class Batch(BaseModel):
    count: int = Field(ge=1, le=1000)
    gap: int = Field(ge=0, le=60)
    seed: int = Field(ge=0, le=1000000)


def parse_csv(text):
    if not isinstance(text, str) or len(text) > 250000:
        raise ValueError("Размер CSV превышает 250 000 символов")
    rows = csv.DictReader(io.StringIO(text.lstrip("\ufeff")), strict=True)
    if rows.fieldnames != ["name", "arrival", "duration", "load"]:
        raise ValueError("Заголовок CSV должен быть name,arrival,duration,load")
    jobs = []
    for line, row in enumerate(rows, 2):
        try:
            jobs.append(Job(**row))
        except (ValidationError, TypeError):
            raise ValueError(f"Проверьте строку {line} в CSV")
    if not jobs:
        raise ValueError("Файл пуст")
    return jobs


def record(job, source, owner, previous=None):
    raw = job.model_dump()
    content = encode(raw)
    stamp = now()
    return dict(job=raw, source=source, owner=owner, created=previous["created"] if previous else stamp,
                modified=stamp, accessed=stamp, size=len(content), digest=sha(content), archived=False)


def age(stamp):
    return (datetime.fromisoformat(now()) - datetime.fromisoformat(stamp)).days


def state(db, user, catalog, data):
    users = db.scalars(select(User).order_by(User.id)).all()
    logs = db.scalars(select(Entry).order_by(Entry.id.desc()).limit(200))
    copies = db.scalars(select(Backup).order_by(Backup.id.desc()))
    return dict(**data, revision=catalog.revision, role=user.role, name=user.name,
                count=len(users), users=[dict(id=u.id, name=u.name, role=u.role)
                                         for u in users] if user.role == "admin" else [],
                audit=[dict(time=e.time, name=e.user, action=e.action) for e in logs],
                backups=[dict(id=b.id, time=b.time, parent=b.parent, size=len(b.payload),
                              digest=b.digest) for b in copies] if user.role == "admin" else [])


def change(db, user, data, action, body):
    jobs = data["jobs"]
    key = body.get("key")
    if action in ("add", "generate", "import"):
        if action == "generate":
            batch = generate(**Batch(**body["batch"]).model_dump())
            source = "generated"
        elif action == "import":
            batch = parse_csv(body["text"])
            source = "csv"
        else:
            batch = [Job(**body["job"])]
            source = "manual"
        if len(jobs) + len(batch) > 1000:
            raise ValueError("Предел каталога - 1000 заданий с учётом архива")
        for job in batch:
            jobs[uuid4().hex] = record(job, source, user.name)
        return f"Добавлено заданий ({source}) - {len(batch)}, первое - {batch[0].name}"
    if action in ("edit", "archive", "delete"):
        if key not in jobs:
            raise ValueError("Задание отсутствует")
        old = jobs[key]
        title = old["job"]["name"]
        if action == "edit":
            jobs[key] = record(Job(**body["job"]), old["source"], old["owner"], old)
            return f"Изменено задание {title}, версия {old['digest'][:10]} -> {jobs[key]['digest'][:10]}"
        if action == "archive":
            old["archived"] = not old["archived"]
            if not old["archived"]:
                old["modified"] = now()
            return ("Архивирование " if old["archived"] else "Возврат из архива ") + title
        if body.get("confirm") != key:
            raise ValueError("Подтвердите удаление")
        del jobs[key]
        return f"Удаление задания {title} ({key[:8]})"
    if action == "run":
        active = [v for v in jobs.values() if not v["archived"]]
        result = compare([Job(**v["job"]) for v in active], Settings(**body["settings"]))
        stamp = now()
        for v in active:
            v["accessed"] = stamp
        result["time"] = stamp
        data["history"] = [result] + data["history"][:19]
        return f"Расчёт для {len(active)} заданий, активных узлов - {result['best']['active']}"
    if action == "rules":
        data["rules"] = Rules(**body["rules"]).model_dump()
        return "Изменены сроки и показатели хранения"
    if action == "role":
        target = db.get(User, int(body["id"]))
        role = body["role"]
        if not target or target.id == user.id or role not in ("admin", "operator", "viewer"):
            raise ValueError("Нельзя назначить эту роль")
        target.role = role
        return f"Изменение прав {target.name} - {role}"
    if action in ("full", "delta"):
        backup(db, data, action == "delta")
        return "Полная копия" if action == "full" else "Инкрементальная копия"
    if action in ("verify", "restore"):
        number = int(body["id"])
        restored = recover(db, number)
        if action == "verify":
            return f"Цепочка №{number} проверена, заданий - {len(restored['jobs'])}"
        if body.get("confirm") != number:
            raise ValueError("Подтвердите восстановление")
        backup(db, data, False)
        data.update(restored)
        return f"Каталог восстановлен из копии №{number}, заданий - {len(data['jobs'])}"
    raise ValueError("Действие не найдено")


@app.post("/api/{action}")
def api(action: str, request: Request, body: dict):
    user_id = sessions.get("session:" + request.cookies.get("session", ""))
    if not user_id:
        raise HTTPException(401, "Войдите в систему")
    with Session.begin() as db:
        catalog, data = read_catalog(db)
        user = db.get(User, int(user_id))
        if not user:
            raise HTTPException(401, "Войдите в систему")
        if action == "state":
            archived = 0
            for item in data["jobs"].values():
                if not item["archived"] and age(item["modified"]) >= data["rules"][item["source"]]:
                    item["archived"] = True
                    archived += 1
            if archived:
                log(db, "Система", f"Истёк срок хранения, архивировано - {archived}")
                save(catalog, data)
            return state(db, user, catalog, data)
        if user.role != "admin" and (user.role != "operator" or action not in
                                     {"add", "edit", "archive", "import", "generate", "run"}):
            raise HTTPException(403, "Недостаточно прав")
        if body.get("revision") != catalog.revision:
            raise HTTPException(409, "Каталог изменился. Обновите страницу и повторите операцию.")
        try:
            message = change(db, user, data, action, body)
        except (ValidationError, TypeError, KeyError, csv.Error):
            raise HTTPException(422, "Проверьте типы, диапазоны и обязательные поля")
        except ValueError as error:
            raise HTTPException(422, str(error))
        save(catalog, data)
        log(db, user.name, message)
        return {"message": message}
