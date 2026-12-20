"""В одной лаборатории до 1000 заданий. Изменения каталога сериализуются в БД."""
import hashlib
import json
import os
from datetime import datetime, timezone

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from sqlalchemy import create_engine, Integer, String, LargeBinary, select
from sqlalchemy.orm import DeclarativeBase, mapped_column, sessionmaker

engine = create_engine("postgresql+psycopg://voltqueue:" + os.environ["DB_PASSWORD"]
                       + "@127.0.0.1:55436/voltqueue", pool_pre_ping=True)
Session = sessionmaker(engine, expire_on_commit=False)
cipher = Fernet(os.environ["DATA_KEY"].encode())


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id = mapped_column(Integer, primary_key=True)
    name = mapped_column(String, unique=True, nullable=False)
    password = mapped_column(String, nullable=False)
    role = mapped_column(String, nullable=False)


class Catalog(Base):
    __tablename__ = "catalog"
    id = mapped_column(Integer, primary_key=True)
    revision = mapped_column(Integer, nullable=False)
    payload = mapped_column(LargeBinary, nullable=False)


class Entry(Base):
    __tablename__ = "audit"
    id = mapped_column(Integer, primary_key=True)
    time = mapped_column(String)
    user = mapped_column(String)
    action = mapped_column(String)


class Backup(Base):
    __tablename__ = "backups"
    id = mapped_column(Integer, primary_key=True)
    time = mapped_column(String)
    parent = mapped_column(Integer, nullable=True)
    payload = mapped_column(LargeBinary)
    digest = mapped_column(String)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def log(db, user, action):
    db.add(Entry(time=now(), user=user, action=action))


def setup():
    Base.metadata.create_all(engine)
    with Session.begin() as db:
        if not db.get(Catalog, 1):
            data = dict(jobs={}, history=[], rules=dict(manual=90, csv=90, generated=90,
                        dark=30, price=2, power=0.01))
            db.add(Catalog(id=1, revision=0, payload=cipher.encrypt(encode(data))))


def read_catalog(db):
    catalog = db.scalar(select(Catalog).where(Catalog.id == 1).with_for_update())
    return catalog, json.loads(cipher.decrypt(catalog.payload))


def save(catalog, data):
    catalog.payload = cipher.encrypt(encode(data))
    catalog.revision += 1


def recover(db, number):
    chain = []
    while number:
        row = db.get(Backup, number)
        if not row or sha(row.payload) != row.digest or (row.parent and row.parent >= number):
            raise HTTPException(409, "Нарушена целостность цепочки резервных копий")
        try:
            chain.append(json.loads(cipher.decrypt(row.payload)))
        except InvalidToken:
            raise HTTPException(409, "Копия повреждена или зашифрована другим ключом")
        number = row.parent
    if not chain:
        raise HTTPException(404, "Копия не найдена")
    data = chain.pop()
    for delta in reversed(chain):
        for key in delta["removed"]:
            data["jobs"].pop(key, None)
        data["jobs"].update(delta["changed"])
        data.update(delta["meta"])
    return data


def backup(db, data, incremental):
    parent = db.scalar(select(Backup.id).order_by(Backup.id.desc()).limit(1)) if incremental else None
    if incremental and not parent:
        raise HTTPException(409, "Сначала создайте полную копию")
    content = data
    if parent:
        old = recover(db, parent)["jobs"]
        current = data["jobs"]
        content = dict(removed=sorted(old.keys() - current.keys()),
                       changed={k: v for k, v in current.items() if old.get(k) != v},
                       meta={k: v for k, v in data.items() if k != "jobs"})
    payload = cipher.encrypt(encode(content))
    db.add(Backup(time=now(), parent=parent, payload=payload, digest=sha(payload)))
    db.flush()
