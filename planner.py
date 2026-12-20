"""Расчёт очереди с фиксированным размером пула на один пакет."""
from heapq import heapify, heapreplace
from random import Random
from statistics import mean

from pydantic import BaseModel, ConfigDict, Field

# Dell PowerEdge R740, SPECpower_ssj2008-20190409-00952, шаг нагрузки 10 %.
POWER = (49.8, 114, 137, 159, 182, 208, 240, 277, 319, 376, 432)


class Settings(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    nodes: int = Field(8, ge=1, le=64)
    sleep: float = Field(5, ge=0, le=49.8)
    tariff: float = Field(7, ge=0, le=10000)
    delay: float = Field(10, ge=0, le=100)
    wait: float = Field(5, ge=0, le=1440)


class Job(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    arrival: int = Field(ge=0, le=100000)
    duration: int = Field(ge=1, le=1440)
    load: int = Field(ge=10, le=100, multiple_of=10)


def generate(count=120, gap=6, seed=42):
    rng = Random(seed)
    clock = 0
    jobs = []
    for i in range(count):
        if i:
            clock += rng.randint(0, 2 * gap)
        jobs.append(Job(name=f"Пакет {i+1:04}", arrival=clock,
                        duration=rng.randint(5, 35), load=10 * rng.randint(2, 10)))
    return jobs


def simulate(ordered, settings, active, trace=False):
    available = [(0, node + 1) for node in range(active)]
    heapify(available)
    waits, timeline = [], []
    busy_minutes = work = 0
    for job in ordered:
        free, node = available[0]
        start = max(free, job.arrival)
        finish = start + job.duration
        heapreplace(available, (finish, node))
        waits.append(start - job.arrival)
        busy_minutes += job.duration
        work += POWER[job.load // 10] * job.duration
        if trace:
            timeline.append(dict(name=job.name, node=node, start=start, end=finish,
                                 arrival=job.arrival, load=job.load))
    horizon = max(end for end, _ in available) - ordered[0].arrival
    idle = (active * horizon - busy_minutes) * POWER[0]
    reserve = (settings.nodes - active) * horizon * settings.sleep
    energy = (work + idle + reserve) / 60000
    return dict(active=active, minutes=horizon, wait=mean(waits), worst=max(waits),
                busy=work / 60000, idle=idle / 60000, sleep=reserve / 60000,
                energy=energy, cost=energy * settings.tariff,
                usage=100 * busy_minutes / (active * horizon), timeline=timeline)


def compare(jobs, settings):
    if not jobs:
        raise ValueError("Добавьте хотя бы одно задание")
    ordered = sorted(jobs, key=lambda job: job.arrival)
    options = [simulate(ordered, settings, k) for k in range(1, settings.nodes + 1)]
    base = options[-1]
    for row in options:
        row["ok"] = (row["minutes"] <= base["minutes"] * (1 + settings.delay / 100)
                     and row["wait"] <= base["wait"] + settings.wait)
    best = min((row for row in options if row["ok"]),
               key=lambda row: (row["energy"], row["wait"], row["minutes"]))
    plan = simulate(ordered, settings, best["active"], trace=True)
    return dict(count=len(jobs), options=options, base=base, best=plan,
                saving=100 * (1 - plan["energy"] / base["energy"]),
                settings=settings.model_dump())
