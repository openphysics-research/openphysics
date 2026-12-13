interface Color {
  red: number;
  green: number;
  blue: number;
  alpha: number;
}

const clamp = (value: number, maximum: number): number => Math.max(0, Math.min(maximum, value));
const numberPattern = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i;

/** The graph palette uses hex colours. Numeric rgb/rgba also covers resolved
 * theme colours without needing a DOM or retaining dynamic background values. */
function parseColor(value: string): Color | null {
  const color = value.trim();
  const hex = /^#([\da-f]{3}|[\da-f]{4}|[\da-f]{6}|[\da-f]{8})$/i.exec(color);
  if (hex) {
    const digits = hex[1].length <= 4 ? [...hex[1]].map(digit => digit + digit).join("") : hex[1];
    return {
      red: parseInt(digits.slice(0, 2), 16),
      green: parseInt(digits.slice(2, 4), 16),
      blue: parseInt(digits.slice(4, 6), 16),
      alpha: digits.length === 8 ? parseInt(digits.slice(6, 8), 16) / 255 : 1,
    };
  }

  const rgb = /^rgba?\((.*)\)$/i.exec(color);
  if (!rgb) return null;
  let channels: string[];
  if (rgb[1].includes(",")) {
    channels = rgb[1].split(",").map(channel => channel.trim());
  } else {
    const parts = rgb[1].split("/");
    if (parts.length > 2) return null;
    channels = parts[0].trim().split(/\s+/);
    if (channels.length !== 3) return null;
    if (parts.length === 2) channels.push(parts[1].trim());
  }
  if ((channels.length !== 3 && channels.length !== 4) || channels.some(channel => !numberPattern.test(channel))) return null;
  const values = channels.map(Number);
  if (values.some(value => !Number.isFinite(value))) return null;
  return {
    red: clamp(values[0], 255),
    green: clamp(values[1], 255),
    blue: clamp(values[2], 255),
    alpha: channels.length === 4 ? clamp(values[3], 1) : 1,
  };
}

/** Retain strength of a colour's contrast against its actual opaque parent.
 * Source alpha is included before strength, and channels round only once.
 * Supported hex and numeric rgb/rgba colours produce opaque #rrggbb. Other CSS
 * colours (including variables and names), translucent backgrounds and invalid
 * strengths return the foreground unchanged, preserving custom overrides. */
export function blendColor(foreground: string, background: string, strength: number): string {
  const source = parseColor(foreground);
  const parent = parseColor(background);
  if (!source || !parent || parent.alpha !== 1 || !Number.isFinite(strength)) return foreground;
  const amount = source.alpha * clamp(strength, 1);
  const channel = (sourceValue: number, parentValue: number): string =>
    Math.round(parentValue + (sourceValue - parentValue) * amount).toString(16).padStart(2, "0");
  return `#${channel(source.red, parent.red)}${channel(source.green, parent.green)}${channel(source.blue, parent.blue)}`;
}
