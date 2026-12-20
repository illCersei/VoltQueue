const { createApp } = Vue;
const day = 86400000;
const blank = () => ({ name: "", arrival: 0, duration: 20, load: 60 });
const initial = () => ({ nodes: 8, sleep: 5, delay: 10, wait: 5, tariff: 7 });
const fmt = (n, digits = 2) => Number(n).toLocaleString("ru-RU", { maximumFractionDigits: digits });
const date = (value) => new Date(value).toLocaleString("ru-RU");
const types = { manual: "Вручную", csv: "CSV", generated: "Генератор" };
const roles = { admin: "Администратор", operator: "Оператор", viewer: "Аудитор" };
const menus = [
  "Обзор",
  "Задания",
  "Планировщик",
  "Хранение",
  "Копии",
  "Журнал",
  "Пользователи",
  "Об авторе",
];
async function post(path, data = {}) {
  const response = await fetch("/" + path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
  const value = await response.json();
  if (!response.ok) throw Object.assign(new Error(value.detail), { status: response.status });
  return value;
}
createApp({
  data: () => ({
    s: null,
    loading: true,
    busy: false,
    notice: "",
    error: "",
    tab: 0,
    register: false,
    login: { name: "", password: "" },
    settings: initial(),
    batch: { count: 120, gap: 6, seed: 42 },
    selected: 0,
    job: blank(),
    key: null,
    editing: false,
    q: "",
    filter: "",
    source: "",
    minSize: 0,
    before: "",
    sort: "arrival",
    reverse: false,
    focused: null,
    menu: menus,
    roles,
    types,
    fmt,
    date,
  }),
  computed: {
    admin() {
      return this.s.role === "admin";
    },
    editor() {
      return this.s.role !== "viewer";
    },
    result() {
      return this.s.history[this.selected];
    },
    rows() {
      const seen = new Set(),
        names = new Map();
      return Object.entries(this.s.jobs).map(([id, v]) => {
        const flags = [];
        if (seen.has(v.digest)) flags.push("Дубликат");
        if (names.has(v.job.name) && names.get(v.job.name) !== v.digest) flags.push("Версия");
        if ((Date.now() - Date.parse(v.accessed)) / day >= this.s.rules.dark) flags.push("Без обращений");
        if (v.archived) flags.push("Архив");
        names.set(v.job.name, v.digest);
        seen.add(v.digest);
        return { id, ...v, ...v.job, flags };
      });
    },
    active() {
      return this.rows.filter((x) => !x.archived).length;
    },
    visible() {
      const q = this.q.toLowerCase();
      return this.rows
        .filter(
          (x) =>
            [x.name, x.owner, x.digest, x.load, x.duration, x.arrival]
              .join(" ")
              .toLowerCase()
              .includes(q) &&
            (!this.filter || x.flags.includes(this.filter)) &&
            (!this.source || x.source === this.source) &&
            x.size >= this.minSize &&
            (!this.before || x.accessed.slice(0, 10) <= this.before),
        )
        .sort((a, b) => {
          const x = a[this.sort],
            y = b[this.sort];
          return (this.reverse ? -1 : 1) * (typeof x === "number" ? x - y : x.localeCompare(y, "ru"));
        });
    },
    volume() {
      const sum = (list) => list.reduce((n, r) => n + r.size, 0);
      const total = sum(this.rows);
      const waste = sum(
        this.rows.filter((x) => x.flags.some((f) => ["Дубликат", "Без обращений"].includes(f))),
      );
      return {
        total,
        waste,
        byType: Object.keys(types).map((t) => [types[t], sum(this.rows.filter((x) => x.source === t))]),
      };
    },
  },
  methods: {
    go(i) {
      this.tab = i;
      this.focused = null;
      this.editing = false;
      this.error = "";
      window.scrollTo(0, 0);
    },
    fail(e) {
      if (e.status === 401) this.s = null;
      this.error = e.message || "Нет связи с приложением";
    },
    async refresh() {
      const data = await post("api/state");
      this.s = data;
      if (!data.history[this.selected]) this.selected = 0;
    },
    async sign() {
      this.busy = true;
      this.error = "";
      try {
        await post(this.register ? "auth/register" : "auth/login", this.login);
        this.login.password = "";
        await this.refresh();
        this.go(0);
      } catch (e) {
        this.fail(e);
      } finally {
        this.busy = false;
      }
    },
    async exit() {
      try {
        await post("logout");
        this.s = null;
        this.register = false;
        this.selected = 0;
        this.notice = "";
        this.error = "";
        this.job = blank();
      } catch (e) {
        this.fail(e);
      }
    },
    async act(action, data = {}, to = this.tab) {
      if (this.busy) return;
      this.busy = true;
      this.error = "";
      try {
        const r = await post("api/" + action, { ...data, revision: this.s.revision });
        this.selected = 0;
        await this.refresh();
        this.go(to);
        this.notice = r.message;
        clearTimeout(this.timer);
        this.timer = setTimeout(() => (this.notice = ""), 4000);
      } catch (e) {
        this.fail(e);
      } finally {
        this.busy = false;
      }
    },
    edit(row) {
      this.key = row?.id;
      this.job = row ? { ...row.job } : blank();
      this.editing = true;
      this.focused = null;
      window.scrollTo(0, 0);
    },
    remove(row) {
      if (confirm("Удалить из каталога задание «" + row.name + "»?"))
        this.act("delete", { key: row.id, confirm: row.id });
    },
    restore(id) {
      if (
        confirm(
          "Восстановить каталог, правила и историю из копии №" +
            id +
            "? Текущее состояние сохранится в новой полной копии.",
        )
      )
        this.act("restore", { id, confirm: id });
    },
    async upload(event) {
      const file = event.target.files[0];
      if (!file) return;
      try {
        if (file.size > 1000000) throw new Error("Файл больше 1 МБ");
        await this.act("import", { text: await file.text() });
      } catch (e) {
        this.fail(e);
      } finally {
        event.target.value = "";
      }
    },
    download(name, data) {
      const url = URL.createObjectURL(
        new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }),
      );
      const a = document.createElement("a");
      a.href = url;
      a.download = name + ".json";
      a.click();
      URL.revokeObjectURL(url);
    },
    changeSort(k) {
      this.reverse = this.sort === k ? !this.reverse : false;
      this.sort = k;
    },
    visibleTab(i) {
      return this.admin || ![4, 6].includes(i);
    },
  },
  async mounted() {
    try {
      await this.refresh();
    } catch (e) {
      if (e.status !== 401) this.fail(e);
    } finally {
      this.loading = false;
    }
  },
}).mount("#app");
