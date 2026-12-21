import type { Meta } from "./api";

export function fmtDate(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(d.getDate())}.${p(d.getMonth() + 1)}.${d.getFullYear()} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

export function userName(meta: Meta, id: number | null): string {
  if (!id) return "—";
  return meta.users.find((u) => u.id === id)?.name ?? `#${id}`;
}
