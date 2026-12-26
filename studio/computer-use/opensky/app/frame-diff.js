// Small raw frames tell whether a screen changed and whether it has settled,
// without decoding a picture or sending one anywhere.
function readPpm(data) {
  const head = /^P6\s+(\d+)\s+(\d+)\s+255\s/.exec(
    data.subarray(0, 64).toString("latin1"),
  );
  if (!head) throw Error("Invalid screen sample.");
  const width = Number(head[1]),
    height = Number(head[2]),
    pixels = data.subarray(head[0].length);
  if (pixels.length < width * height * 3) throw Error("Invalid screen sample.");
  return { width, height, pixels };
}

// The share of the picture that changed, and where, in thousandths. Small
// differences are cursor blinks, dithering or JPEG-like noise.
function compare(before, after, tolerance = 30) {
  if (
    !before ||
    !after ||
    before.width !== after.width ||
    before.height !== after.height
  )
    return { ratio: 1, region: { x: 0, y: 0, w: 1000, h: 1000 } };
  const { width, height } = after,
    a = before.pixels,
    b = after.pixels;
  let count = 0,
    left = width,
    top = height,
    right = -1,
    bottom = -1;
  for (let y = 0, i = 0; y < height; y++)
    for (let x = 0; x < width; x++, i += 3) {
      const difference =
        Math.abs(a[i] - b[i]) +
        Math.abs(a[i + 1] - b[i + 1]) +
        Math.abs(a[i + 2] - b[i + 2]);
      if (difference <= tolerance) continue;
      count++;
      if (x < left) left = x;
      if (x > right) right = x;
      if (y < top) top = y;
      if (y > bottom) bottom = y;
    }
  if (!count) return { ratio: 0, region: null };
  return {
    ratio: count / (width * height),
    region: {
      x: Math.round((left * 1000) / width),
      y: Math.round((top * 1000) / height),
      w: Math.round(((right - left + 1) * 1000) / width),
      h: Math.round(((bottom - top + 1) * 1000) / height),
    },
  };
}

// The pixel size of a PNG or JPEG, from its header.
function imageSize(data) {
  if (data.length > 24 && data.readUInt32BE(0) === 0x89504e47)
    return { width: data.readUInt32BE(16), height: data.readUInt32BE(20) };
  if (data[0] === 0xff && data[1] === 0xd8)
    for (let i = 2; i + 9 < data.length;) {
      if (data[i] !== 0xff) break;
      const marker = data[i + 1];
      if (
        marker >= 0xc0 &&
        marker <= 0xcf &&
        ![0xc4, 0xc8, 0xcc].includes(marker)
      )
        return {
          width: data.readUInt16BE(i + 7),
          height: data.readUInt16BE(i + 5),
        };
      i += 2 + data.readUInt16BE(i + 2);
    }
  throw Error("Unknown image format.");
}

module.exports = { readPpm, compare, imageSize };
