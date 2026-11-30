/**
 * Minimal ZIP archives for the spreadsheet files of the interface: stored or
 * deflated entries, without encryption or ZIP64.
 */

/** An archive that cannot be read: not a ZIP, encrypted, or too large. */
export class ZipError extends Error {}

export interface ZipEntry {
  name: string;
  data: Uint8Array;
}

/** Uncompressed bytes an archive may hold in total, against ZIP bombs. */
const MAX_UNCOMPRESSED = 64 * 1024 * 1024;

const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    table[n] = c >>> 0;
  }
  return table;
})();

export function crc32(data: Uint8Array) {
  let c = 0xffffffff;
  for (const byte of data) c = CRC_TABLE[(c ^ byte) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function concat(chunks: Uint8Array[]) {
  const result = new Uint8Array(chunks.reduce((n, c) => n + c.length, 0));
  let offset = 0;
  for (const chunk of chunks) {
    result.set(chunk, offset);
    offset += chunk.length;
  }
  return result;
}

/** Pipe bytes through a (de)compression stream, stopping beyond `limit` bytes. */
async function pipe(
  data: Uint8Array,
  stream: CompressionStream | DecompressionStream,
  limit = Infinity,
) {
  const reader = new Blob([data as BlobPart])
    .stream()
    .pipeThrough(stream)
    .getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read().catch(() => {
      // Corrupt deflate data: the browser's error says little.
      throw new ZipError("Damaged ZIP archive");
    });
    if (done) break;
    size += value.length;
    if (size > limit) {
      await reader.cancel();
      throw new ZipError("The archive is too large");
    }
    chunks.push(value);
  }
  return concat(chunks);
}

/** MS-DOS time and date fields of a ZIP entry. */
function dosDateTime(date: Date) {
  const year = Math.max(date.getFullYear(), 1980);
  return {
    time:
      (date.getHours() << 11) |
      (date.getMinutes() << 5) |
      (date.getSeconds() >> 1),
    date: ((year - 1980) << 9) | ((date.getMonth() + 1) << 5) | date.getDate(),
  };
}

/** A ZIP archive of the entries, deflated when the browser can compress. */
export async function writeZip(entries: ZipEntry[], modified = new Date()) {
  const encoder = new TextEncoder();
  const { time, date } = dosDateTime(modified);
  const local: Uint8Array[] = [];
  const central: Uint8Array[] = [];
  let offset = 0;
  for (const entry of entries) {
    const name = encoder.encode(entry.name);
    const deflate = typeof CompressionStream === "function";
    const body = deflate
      ? await pipe(entry.data, new CompressionStream("deflate-raw"))
      : entry.data;
    const crc = crc32(entry.data);
    const header = new Uint8Array(30 + name.length);
    const view = new DataView(header.buffer);
    view.setUint32(0, 0x04034b50, true);
    view.setUint16(4, 20, true);
    // Bit 11: names are UTF-8.
    view.setUint16(6, 0x0800, true);
    view.setUint16(8, deflate ? 8 : 0, true);
    view.setUint16(10, time, true);
    view.setUint16(12, date, true);
    view.setUint32(14, crc, true);
    view.setUint32(18, body.length, true);
    view.setUint32(22, entry.data.length, true);
    view.setUint16(26, name.length, true);
    header.set(name, 30);
    const record = new Uint8Array(46 + name.length);
    const directory = new DataView(record.buffer);
    directory.setUint32(0, 0x02014b50, true);
    directory.setUint16(4, 20, true);
    record.set(header.subarray(4, 30), 6);
    directory.setUint32(42, offset, true);
    record.set(name, 46);
    local.push(header, body);
    central.push(record);
    offset += header.length + body.length;
  }
  const directory = concat(central);
  const end = new Uint8Array(22);
  const view = new DataView(end.buffer);
  view.setUint32(0, 0x06054b50, true);
  view.setUint16(8, entries.length, true);
  view.setUint16(10, entries.length, true);
  view.setUint32(12, directory.length, true);
  view.setUint32(16, offset, true);
  return concat([...local, directory, end]);
}

/** The entries of a ZIP archive by name, read through its central directory. */
export async function readZip(data: Uint8Array) {
  const view = new DataView(data.buffer, data.byteOffset, data.byteLength);
  let end = -1;
  for (let i = data.length - 22; i >= Math.max(0, data.length - 65557); i--)
    if (view.getUint32(i, true) === 0x06054b50) {
      end = i;
      break;
    }
  if (end < 0) throw new ZipError("Not a ZIP archive");
  const count = view.getUint16(end + 10, true);
  let position = view.getUint32(end + 16, true);
  if (count === 0xffff || position === 0xffffffff)
    throw new ZipError("ZIP64 archives are not supported");
  const decoder = new TextDecoder();
  const entries = new Map<string, Uint8Array>();
  let total = 0;
  for (let i = 0; i < count; i++) {
    if (
      position + 46 > data.length ||
      view.getUint32(position, true) !== 0x02014b50
    )
      throw new ZipError("Damaged ZIP archive");
    const flags = view.getUint16(position + 8, true);
    const method = view.getUint16(position + 10, true);
    const compressed = view.getUint32(position + 20, true);
    const size = view.getUint32(position + 24, true);
    const nameLength = view.getUint16(position + 28, true);
    const extra = view.getUint16(position + 30, true);
    const comment = view.getUint16(position + 32, true);
    const offset = view.getUint32(position + 42, true);
    const name = decoder.decode(
      data.subarray(position + 46, position + 46 + nameLength),
    );
    position += 46 + nameLength + extra + comment;
    if (flags & 1) throw new ZipError("Encrypted archives are not supported");
    total += size;
    if (total > MAX_UNCOMPRESSED)
      throw new ZipError("The archive is too large");
    if (
      offset + 30 > data.length ||
      view.getUint32(offset, true) !== 0x04034b50
    )
      throw new ZipError("Damaged ZIP archive");
    const start =
      offset +
      30 +
      view.getUint16(offset + 26, true) +
      view.getUint16(offset + 28, true);
    const body = data.subarray(start, start + compressed);
    if (method === 0) entries.set(name, body);
    else if (method === 8)
      entries.set(
        name,
        await pipe(body, new DecompressionStream("deflate-raw"), size),
      );
    else throw new ZipError(`Unsupported ZIP compression method ${method}`);
  }
  return entries;
}
