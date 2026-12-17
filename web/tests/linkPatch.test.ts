import { describe, expect, it } from "vitest";

import { formFor, impairmentLabel, linkPatch, type TopologyLink } from "../src/topology/linkPatch";
import { topology } from "./topology";

const access = (): TopologyLink => topology().links[2]!; // c:eth1, access VLAN 200
const trunk = (): TopologyLink => ({ ...access(), mode: "trunk", vlan: null, vlans: [100, 200] });

describe("linkPatch", () => {
  it("sends nothing for an untouched form, and only what changed", () => {
    expect(linkPatch(access(), formFor(access()))).toEqual({ patch: {} });
    expect(linkPatch(trunk(), formFor(trunk()))).toEqual({ patch: {} });
    const f = formFor(access());
    expect(linkPatch(access(), { ...f, vlans: "100" })).toEqual({ patch: { vlan: 100 } });
    expect(linkPatch(access(), { ...f, state: "down" })).toEqual({ patch: { state: "down" } });
  });

  it("changing mode sends the mode with the other kind of VLAN field", () => {
    const toTrunk = linkPatch(access(), { ...formFor(access()), mode: "trunk", vlans: "100, 200 300" });
    expect(toTrunk).toEqual({ patch: { mode: "trunk", vlans: [100, 200, 300] } });
    // Same single VLAN, but a mode change still has to say which VLAN.
    const toAccess = linkPatch(trunk(), { ...formFor(trunk()), mode: "access", vlans: "200" });
    expect(toAccess).toEqual({ patch: { mode: "access", vlan: 200 } });
  });

  it("refuses VLAN text the server would refuse", () => {
    const f = formFor(access());
    for (const [vlans, mode] of [["0", "access"], ["4095", "access"], ["1.5", "access"], ["x", "access"],
                                 ["100, 200", "access"], ["", "trunk"], ["100, 100", "trunk"]] as const) { // prettier-ignore
      expect(linkPatch(access(), { ...f, vlans, mode }), `${mode} ${vlans}`).toHaveProperty("error");
    }
  });

  it("an impairment is sent whole; all zero (or blank) removes it", () => {
    const f = formFor(access());
    const imp = { delayUs: "500", jitterUs: "50", lossPct: "0.5", rateMbit: "0" };
    expect(linkPatch(access(), { ...f, impairment: imp })).toEqual({
      patch: { impairment: { delayUs: 500, jitterUs: 50, lossPct: 0.5 } },
    });
    const impaired = { ...access(), impairment: { delayUs: 500 } };
    const g = formFor(impaired);
    expect(g.impairment.delayUs).toBe("500");
    expect(linkPatch(impaired, g)).toEqual({ patch: {} });
    const cleared = { ...g, impairment: { ...g.impairment, delayUs: "" } };
    expect(linkPatch(impaired, cleared)).toEqual({ patch: { impairment: null } });
    // Changing one field sends the whole new set (PATCH replaces the impairment).
    const more = { ...g, impairment: { ...g.impairment, lossPct: "1" } };
    expect(linkPatch(impaired, more)).toEqual({ patch: { impairment: { delayUs: 500, lossPct: 1 } } });
  });

  it("refuses impossible impairments", () => {
    const f = formFor(access());
    const zero = f.impairment;
    for (const imp of [{ ...zero, delayUs: "-1" }, { ...zero, delayUs: "1.5" }, { ...zero, lossPct: "101" },
                       { ...zero, rateMbit: "fast" }, { ...zero, jitterUs: "5" }]) { // prettier-ignore
      expect(linkPatch(access(), { ...f, impairment: imp }), JSON.stringify(imp)).toHaveProperty("error");
    }
  });

  it("labels impairments the way tc would say them", () => {
    expect(impairmentLabel(null)).toBe("");
    expect(impairmentLabel({ delayUs: 50, jitterUs: 5 })).toBe("+50 µs ±5 µs");
    expect(impairmentLabel({ delayUs: 20000, lossPct: 1, rateMbit: 100 })).toBe("+20 ms · 1% loss · ≤100 Mbit/s");
  });
});
