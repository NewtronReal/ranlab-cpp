// A form from a JSON Schema: the "schema-driven UI" idea in its simplest useful
// form. Flat objects with scalar properties become fields; anything else
// (nesting, arrays, oneOf...) returns null and the page offers a JSON box instead.
export interface Field {
  name: string;
  type: "integer" | "number" | "string" | "boolean";
  required: boolean;
  minimum?: number;
  maximum?: number;
  enum?: string[];
  description?: string;
}

type Obj = Record<string, unknown>;
const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v);
const SCALARS = new Set(["integer", "number", "string", "boolean"]);

export function fieldsFor(schema: unknown): Field[] | null {
  if (schema === null || schema === undefined) return [];
  if (!isObj(schema) || schema.type !== "object") return null;
  const props = schema.properties ?? {};
  if (!isObj(props)) return null;
  const required = new Set(Array.isArray(schema.required) ? schema.required.map(String) : []);
  const out: Field[] = [];
  for (const [name, p] of Object.entries(props)) {
    if (!isObj(p) || typeof p.type !== "string" || !SCALARS.has(p.type)) return null;
    const f: Field = { name, type: p.type as Field["type"], required: required.has(name) };
    if (typeof p.minimum === "number") f.minimum = p.minimum;
    if (typeof p.maximum === "number") f.maximum = p.maximum;
    if (Array.isArray(p.enum)) f.enum = p.enum.map(String);
    if (typeof p.description === "string") f.description = p.description;
    out.push(f);
  }
  return out;
}

// Form strings → the args object. Empty optional fields are left out (so the
// node's defaults apply); a value that doesn't parse is an error, not a guess.
export function argsFrom(fields: Field[], values: Record<string, string>): Record<string, unknown> {
  const args: Record<string, unknown> = {};
  for (const f of fields) {
    const raw = (values[f.name] ?? "").trim();
    if (raw === "") {
      if (f.required) throw new Error(`${f.name} is required`);
      continue;
    }
    if (f.type === "integer" || f.type === "number") {
      const n = Number(raw);
      if (!Number.isFinite(n) || (f.type === "integer" && !Number.isInteger(n))) {
        throw new Error(`${f.name} must be ${f.type === "integer" ? "an integer" : "a number"}`);
      }
      if (f.minimum !== undefined && n < f.minimum) throw new Error(`${f.name} must be ≥ ${f.minimum}`);
      if (f.maximum !== undefined && n > f.maximum) throw new Error(`${f.name} must be ≤ ${f.maximum}`);
      args[f.name] = n;
    } else if (f.type === "boolean") {
      args[f.name] = raw === "true";
    } else {
      args[f.name] = raw;
    }
  }
  return args;
}
