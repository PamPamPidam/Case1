"""Кейс 1. Аномалии в журнале заявок на закупку (ЭЛМА).

Только стандартная библиотека Python. Скрипт читает журнал событий,
собирает маршрут каждой заявки по завершённым действиям и проверяет
шесть правил аномальности. На заявку пишется не больше одной аномалии,
порядок проверки: пропуск руководителя, двойная проверка, исполнение до
бюджета, чрезмерные возвраты, самосогласование, неверная роль.

Запуск:
    python case1_elma.py --input ..\\data\\students.csv --out ..\\data
    python case1_elma.py --input ..\\data\\students.csv --stats
"""

import argparse
import csv
import os
import statistics
from collections import Counter, defaultdict
from datetime import datetime

COMPLETED_TYPES = {"task_completed", "automatic_completed", "process_completed"}

CHECK = "проверка заявки"
MANAGER = "согласование руководителем"
BUDGET = "согласование бюджета"
EXECUTION = "исполнение заявки"
REWORK = "доработка заявки"
REGISTRATION = "регистрация заявки"

EXPECTED_ROLE = {
    CHECK: "specialist",
    MANAGER: "manager",
    BUDGET: "finance",
    EXECUTION: "procurement",
    "проверка договора": "legal",
    "внеплановая проверка": "auditor",
    REWORK: "requester",
}

ALIASES = {
    "case": ["processinstanceid", "caseid", "processid", "instanceid"],
    "event_index": ["eventindex", "event_index", "index", "step"],
    "activity": ["activityname", "activity", "этап", "активность"],
    "event_type": ["eventtype", "event_type", "type"],
    "resource": ["userid", "user", "resource", "исполнитель"],
    "role": ["role", "роль"],
    "timestamp": ["timestamp", "time", "datetime"],
    "request_type": ["requesttype", "request_type", "тип заявки"],
    "amount": ["amount", "sum", "сумма"],
}


def detect_delimiter(path):
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        line = f.readline()
    return ";" if line.count(";") > line.count(",") else ","


def map_columns(fieldnames):
    normalized = {name.strip().lower(): name for name in fieldnames if name}
    mapping = {}
    for key, options in ALIASES.items():
        for option in options:
            for low, original in normalized.items():
                if low == option:
                    mapping[key] = original
                    break
            if key in mapping:
                break
    return mapping


def parse_ts(value):
    if not value:
        return None
    text = value.strip()
    if len(text) > 19 and text[19] in "+-":
        text = text[:19]
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def load(path):
    delimiter = detect_delimiter(path)
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
        reader = csv.DictReader(f, delimiter=delimiter)
        columns = map_columns(reader.fieldnames or [])
        missing = [k for k in ("case", "activity", "event_type") if k not in columns]
        if missing:
            raise SystemExit("Нет обязательных колонок: " + ", ".join(missing) +
                             "\nНайдено: " + ", ".join(reader.fieldnames or []))
        rows = []
        for row in reader:
            case = (row.get(columns["case"]) or "").strip()
            activity = (row.get(columns["activity"]) or "").strip()
            if not case or not activity:
                continue
            try:
                index = int(float(str(row.get(columns.get("event_index"), "0")).replace(",", ".")))
            except ValueError:
                index = 0
            rows.append({
                "case": case,
                "activity": activity,
                "type": (row.get(columns["event_type"]) or "").strip().lower(),
                "role": (row.get(columns.get("role"), "") or "").strip(),
                "user": (row.get(columns.get("resource"), "") or "").strip(),
                "ts": parse_ts(row.get(columns.get("timestamp"), "")),
                "index": index,
                "request_type": (row.get(columns.get("request_type"), "") or "").strip(),
                "amount": row.get(columns.get("amount"), "") or "",
            })
    return rows, columns


def build_cases(rows):
    cases = defaultdict(list)
    for row in rows:
        cases[row["case"]].append(row)
    for events in cases.values():
        events.sort(key=lambda e: (e["index"], e["ts"] or datetime.min))
    return cases


def norm(activity):
    return activity.strip().lower()


def anomaly_for(events):
    completed = [e for e in events if e["type"] in COMPLETED_TYPES]
    acts = [norm(e["activity"]) for e in completed]

    if EXECUTION in acts and MANAGER not in acts:
        return "Пропуск согласования руководителем", (
            "Заявка исполнена, но завершённого задания «Согласование руководителем» в журнале нет: "
            f"маршрут {' > '.join(e['activity'] for e in completed)}"
        )

    checks = [i for i, a in enumerate(acts) if a == CHECK]
    for previous, current in zip(checks, checks[1:]):
        between = acts[previous + 1:current]
        if current == previous + 1 and REWORK not in between:
            return "Двойная проверка", (
                "Два завершения «Проверка заявки» идут подряд, между ними нет «Доработки»: "
                f"позиции {previous + 1} и {current + 1} в маршруте"
            )

    execution = [e for e in completed if norm(e["activity"]) == EXECUTION and e["ts"]]
    budget = [e for e in completed if norm(e["activity"]) == BUDGET and e["ts"]]
    if execution and budget:
        first_execution = min(e["ts"] for e in execution)
        first_budget = min(e["ts"] for e in budget)
        if first_execution < first_budget:
            return "Исполнение до согласования бюджета", (
                f"«Исполнение заявки» завершено {first_execution:%d.%m.%Y %H:%M}, "
                f"а «Согласование бюджета» только {first_budget:%d.%m.%Y %H:%M}"
            )

    reworks = sum(1 for a in acts if a == REWORK)
    if reworks >= 3:
        return "Чрезмерные возвраты", (
            f"Заявка возвращалась на доработку {reworks} раза при норме 0-1"
        )

    applicant = next((e["user"] for e in events
                      if e["type"] == "process_started" and norm(e["activity"]) == REGISTRATION), "")
    managers = [e for e in completed if norm(e["activity"]) == MANAGER]
    for event in managers:
        if applicant and event["user"] and applicant == event["user"]:
            return "Самосогласование", (
                f"Заявитель и согласующий руководитель одно лицо: {applicant}"
            )

    for event in completed:
        expected = EXPECTED_ROLE.get(norm(event["activity"]))
        if expected and event["role"] and event["role"] != expected:
            return "Неверная роль исполнителя", (
                f"На этапе «{event['activity']}» роль {event['role']} вместо {expected}"
            )
    return None


def print_stats(cases, rows):
    types = Counter(e["request_type"] for e in rows if e["request_type"])
    print("типы заявок:", types.most_common())

    routes = Counter()
    for events in cases.values():
        route = tuple(e["activity"] for e in events if e["type"] in COMPLETED_TYPES)
        routes[route] += 1
    print(f"уникальных маршрутов: {len(routes)}")
    for route, count in routes.most_common(3):
        print(f"  {count:4d}  {' > '.join(route)}")

    returns = Counter()
    durations = defaultdict(list)
    for events in cases.values():
        returns[sum(1 for e in events if norm(e["activity"]) == REWORK and e["type"] in COMPLETED_TYPES)] += 1
        for previous, current in zip(events, events[1:]):
            if previous["ts"] and current["ts"]:
                delta = (current["ts"] - previous["ts"]).total_seconds() / 3600.0
                if delta >= 0:
                    durations[current["activity"]].append(delta)
    print("возвраты:", dict(sorted(returns.items())))
    for activity, values in sorted(durations.items(), key=lambda x: -len(x[1]))[:6]:
        print(f"  медиана {activity}: {statistics.median(values):.2f} ч ({len(values)})")

    roles = Counter(e["role"] for e in rows if e["type"] in COMPLETED_TYPES and e["role"])
    print("роли:", roles.most_common())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", default=os.path.join("..", "data"))
    ap.add_argument("--stats", action="store_true", help="показать статистику нормы и выйти")
    args = ap.parse_args()

    if not os.path.exists(args.input):
        raise SystemExit(f"Файл не найден: {args.input}")

    rows, columns = load(args.input)
    cases = build_cases(rows)
    print(f"событий={len(rows)} заявок={len(cases)}")
    print("колонки:", {k: v for k, v in columns.items()})

    if args.stats:
        print_stats(cases, rows)
        return

    found = []
    for case_id in sorted(cases):
        result = anomaly_for(cases[case_id])
        if result:
            found.append([case_id, result[0], result[1]])

    os.makedirs(args.out, exist_ok=True)
    path = os.path.join(args.out, "anomalies.csv")
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["ProcessInstanceId", "AnomalyType", "Explanation"])
        writer.writerows(found)

    summary = Counter(row[1] for row in found)
    path2 = os.path.join(args.out, "anomaly_summary.csv")
    with open(path2, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["AnomalyType", "Rows", "Cases"])
        for name, count in summary.most_common():
            writer.writerow([name, count, count])

    print(f"аномалий={len(found)} уникальных заявок={len({r[0] for r in found})}")
    for name, count in summary.most_common():
        print(f"  {name}: {count}")
    print(f"записаны {path}, {path2}")


if __name__ == "__main__":
    main()
