// The link editor's form → the smallest PATCH /links/{link} body. Pure, so the
// rules (only what changed; VLAN text → numbers; impairment all-zero = none)
// are tested without a browser. The server checks everything again.
import type { Schemas } from "../api/client";

export type TopologyLink = Schemas["TopologyLink"];
export type LinkPatch = Schemas["LinkPatch"];
export type Impairment = { delayUs?: number; jitterUs?: number; lossPct?: number; rateMbit?: number };

export const IMPAIRMENT_FIELDS = [
  { key: "delayUs", label: "Delay (µs)", step: "1", integer: true },
  { key: "jitterUs", label: "Jitter (µs)", step: "1", integer: true },
  { key: "lossPct", label: "Loss (%)", step: "0.01", integer: false },
  { key: "rateMbit", label: "Rate (Mbit/s, 0 = no limit)", step: "0.1", integer: false },
] as const;
type ImpKey = (typeof IMPAIRMENT_FIELDS)[number]["key"];

export interface LinkForm {
  switch: string;
  mode: "access" | "trunk";
  vlans: string; // "100" for access, "100, 200" for trunk
  state: "up" | "down";
  impairment: Record<ImpKey, string>;
}

export function impairmentOf(link: TopologyLink): Impairment {
  return (link.impairment ?? {}) as Impairment;
}

export function formFor(link: TopologyLink): LinkForm {
  const imp = impairmentOf(link);
  return {
    switch: link.switch,
    mode: link.mode === "trunk" ? "trunk" : "access",
    vlans: (link.mode === "trunk" ? (link.vlans ?? []) : [link.vlan]).join(", "),
    state: link.state === "down" ? "down" : "up",
    impairment: Object.fromEntries(
      IMPAIRMENT_FIELDS.map((f) => [f.key, String(imp[f.key] ?? 0)]),
    ) as Record<ImpKey, string>,
  };
}

export type PatchResult = { patch: LinkPatch } | { error: string };

export function linkPatch(link: TopologyLink, form: LinkForm): PatchResult {
  const patch: LinkPatch = {};
  if (form.switch !== link.switch) patch.switch = form.switch;
  if (form.state !== link.state) patch.state = form.state;

  const vids = form.vlans.split(/[\s,]+/).filter(Boolean);
  if (vids.some((v) => !/^\d+$/.test(v) || Number(v) < 1 || Number(v) > 4094)) {
    return { error: "VLANs are numbers from 1 to 4094" };
  }
  const nums = vids.map(Number);
  if (form.mode === "access") {
    if (nums.length !== 1) return { error: "an access port has exactly one VLAN" };
    if (link.mode !== "access") patch.mode = "access";
    if (link.mode !== "access" || nums[0] !== link.vlan) patch.vlan = nums[0];
  } else {
    if (nums.length === 0) return { error: "a trunk carries at least one VLAN" };
    if (new Set(nums).size !== nums.length) return { error: "a VLAN is listed twice" };
    const same = link.mode === "trunk" && nums.join() === (link.vlans ?? []).join();
    if (link.mode !== "trunk") patch.mode = "trunk";
    if (!same) patch.vlans = nums;
  }

  const now = impairmentOf(link);
  const want: Impairment = {};
  for (const f of IMPAIRMENT_FIELDS) {
    const text = form.impairment[f.key].trim() || "0";
    const v = Number(text);
    if (!Number.isFinite(v) || v < 0 || (f.integer && !Number.isInteger(v))) {
      return { error: `${f.label}: ${f.integer ? "a whole number" : "a number"}, 0 or more` };
    }
    if (f.key === "lossPct" && v > 100) return { error: "Loss (%): at most 100" };
    if (v) want[f.key] = v;
  }
  if (want.jitterUs && !want.delayUs) return { error: "jitter needs a delay to vary around" };
  const differs = IMPAIRMENT_FIELDS.some((f) => (want[f.key] ?? 0) !== (now[f.key] ?? 0));
  // The cast: openapi-typescript types fields that have a default as always present
  // (true of responses); in a request the server fills in the ones left out.
  type Settings = NonNullable<LinkPatch["impairment"]>;
  if (differs) patch.impairment = Object.keys(want).length ? (want as Settings) : null;
  return { patch };
}

export function impairmentLabel(imp: Impairment | null | undefined): string {
  if (!imp) return "";
  const us = (n: number) => (n >= 1000 ? `${n / 1000} ms` : `${n} µs`);
  return [
    imp.delayUs ? `+${us(imp.delayUs)}${imp.jitterUs ? ` ±${us(imp.jitterUs)}` : ""}` : "",
    imp.lossPct ? `${imp.lossPct}% loss` : "",
    imp.rateMbit ? `≤${imp.rateMbit} Mbit/s` : "",
  ]
    .filter(Boolean)
    .join(" · ");
}
