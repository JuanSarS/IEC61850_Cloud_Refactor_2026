// Compose the chart's actual pixels with its DOM labels, legend and spectrum bars.
export function capture(element, captions = []) {
  const bounds = element.getBoundingClientRect();
  const right = Array.from(element.querySelectorAll(".harmonic-axis,table")).reduce(
    (limit, item) => Math.max(limit, item.getBoundingClientRect().right), bounds.right);
  const width = Math.max(right - bounds.left + 2, element.scrollWidth, 1);
  const header = 20 + captions.length * 23;
  const canvas = document.createElement("canvas");
  const scale = 2100 / width;
  canvas.width = 2100;
  canvas.height = Math.ceil((Math.max(bounds.height, element.scrollHeight) + header + 10) * scale);
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  ctx.fillStyle = "white";
  ctx.fillRect(0, 0, width, canvas.height / scale);
  ctx.fillStyle = "#172d40";
  ctx.font = "16px Arial";
  captions.forEach((line, i) => ctx.fillText(line, 10, 22 + i * 23, width - 20));
  ctx.translate(-bounds.x, header - bounds.y);
  function paint(node) {
    const style = getComputedStyle(node);
    if (style.display === "none" || style.visibility === "hidden" || node.matches("button,.u-cursor-x,.u-cursor-y")) return;
    const box = node.getBoundingClientRect();
    if (!box.width || !box.height) return;
    ctx.fillStyle = style.backgroundColor;
    ctx.fillRect(box.x, box.y, box.width, box.height);
    if (node.matches(".u-marker")) {
      ctx.fillStyle = style.borderTopColor;
      ctx.fillRect(box.x, box.y, box.width, box.height);
    }
    if (node instanceof HTMLCanvasElement) {
      ctx.drawImage(node, box.x, box.y, box.width, box.height);
      return;
    }
    for (const child of node.childNodes) {
      if (child.nodeType === 1) paint(child);
      else if (child.nodeType === 3) {
        const range = document.createRange();
        ctx.font = style.fontWeight + " " + style.fontSize + " " + style.fontFamily;
        ctx.fillStyle = style.color;
        for (const token of child.textContent.matchAll(/\S+/g)) {
          range.setStart(child, token.index);
          range.setEnd(child, token.index + token[0].length);
          const rect = range.getBoundingClientRect();
          ctx.fillText(token[0], rect.x, rect.y + rect.height * .80);
        }
      }
    }
  }
  paint(element);
  return canvas.toDataURL("image/png").split(",")[1];
}

export function safeName(value) {
  let name = value.replace(/[^a-zA-Z0-9_-]/g, "_").slice(0,80) || "punto";
  return /^(CON|PRN|AUX|NUL|(?:LPT|COM)[0-9])$/i.test(name) ? "_" + name : name;
}

export function dates() {
  const date = new Date();
  return {export_utc:date.toISOString(), export_colombia:new Date(+date - 5*3600000).toISOString().replace("Z","-05:00")};
}

// ZIP STORE (PNG files are already compressed), UTF-8 names and CRC-32.
export function archive(folder, files) {
  const parts = [], directory = [], encoder = new TextEncoder();
  let offset = 0, centralSize = 0;
  const table = Uint32Array.from({length:256}, (_, n) => {
    for (let i=0; i<8; i++) n = (n >>> 1) ^ (n & 1 ? 0xedb88320 : 0);
    return n;
  });
  function header(length, signature) {
    const view = new DataView(new ArrayBuffer(length));
    view.setUint32(0, signature, true);
    return view;
  }
  for (const [filename, bytes] of Object.entries(files)) {
    const name = encoder.encode(folder + "/" + filename);
    let crc = 0xffffffff;
    for (const byte of bytes) crc = table[(crc ^ byte) & 255] ^ (crc >>> 8);
    const local = header(30,0x04034b50), central = header(46,0x02014b50);
    for (const [view, shift] of [[local,0],[central,2]]) {
      view.setUint16(4+shift,20,true);
      view.setUint16(6+shift,2048,true);
      view.setUint32(14+shift,~crc,true);
      view.setUint32(18+shift,bytes.length,true);
      view.setUint32(22+shift,bytes.length,true);
      view.setUint16(26+shift,name.length,true);
    }
    central.setUint32(42,offset,true);
    parts.push(local.buffer,name,bytes);
    directory.push(central.buffer,name);
    offset += 30+name.length+bytes.length;
    centralSize += 46+name.length;
  }
  const end = header(22,0x06054b50);
  const count = Object.keys(files).length;
  end.setUint16(8,count,true); end.setUint16(10,count,true);
  end.setUint32(12,centralSize,true); end.setUint32(16,offset,true);
  return new Blob([...parts,...directory,end.buffer],{type:"application/zip"});
}

export async function persist(metadata, images, admin=false, dataFiles={}) {
  if (location.hostname === "127.0.0.1") {
    try {
      const response = await fetch(admin ? "/local/panel" : "/local/evidence", {
        method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({metadata,images,data_files:dataFiles})
      });
      if (!response.ok) throw Error("HTTP " + response.status);
      return (await response.json()).folder;
    } catch (error) { if (admin) throw error; }
  }
  const stamp = metadata.export_colombia.slice(0,19).replace("T","_").replaceAll(":","-");
  const point = safeName(metadata.MeasurePoint);
  const files = {"metadata.json":new TextEncoder().encode(JSON.stringify(metadata,null,2))};
  for (const [name,data] of Object.entries(images)) files[name] = Uint8Array.from(atob(data), c=>c.charCodeAt(0));
  for (const [name,content] of Object.entries(dataFiles)) files[name] = new TextEncoder().encode(content);
  const url = URL.createObjectURL(archive(point+"/"+stamp,files));
  const link = Object.assign(document.createElement("a"),{href:url,download:point+"_"+stamp+".zip"});
  link.click();
  setTimeout(()=>URL.revokeObjectURL(url),60000);
  return "Descarga ZIP · "+link.download;
}

