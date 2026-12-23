(function () {
  function srgbChannel(c) {
    const v = c / 255;
    return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
  }

  function luminance(r, g, b) {
    return 0.2126 * srgbChannel(r) + 0.7152 * srgbChannel(g) + 0.0722 * srgbChannel(b);
  }

  function contrastWithWhite(r, g, b) {
    const l = luminance(r, g, b);
    return (1.0 + 0.05) / (l + 0.05);
  }

  function rgbToHsl(r, g, b) {
    r /= 255; g /= 255; b /= 255;
    const max = Math.max(r, g, b), min = Math.min(r, g, b);
    let h = 0, s = 0;
    const l = (max + min) / 2;
    if (max !== min) {
      const d = max - min;
      s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
      switch (max) {
        case r: h = (g - b) / d + (g < b ? 6 : 0); break;
        case g: h = (b - r) / d + 2; break;
        case b: h = (r - g) / d + 4; break;
      }
      h /= 6;
    }
    return [h, s, l];
  }

  function hslToRgb(h, s, l) {
    function hue2rgb(p, q, t) {
      if (t < 0) t += 1;
      if (t > 1) t -= 1;
      if (t < 1 / 6) return p + (q - p) * 6 * t;
      if (t < 1 / 2) return q;
      if (t < 2 / 3) return p + (q - p) * (2 / 3 - t) * 6;
      return p;
    }
    let r, g, b;
    if (s === 0) {
      r = g = b = l;
    } else {
      const q = l < 0.5 ? l * (1 + s) : l + s - l * s;
      const p = 2 * l - q;
      r = hue2rgb(p, q, h + 1 / 3);
      g = hue2rgb(p, q, h);
      b = hue2rgb(p, q, h - 1 / 3);
    }
    return [Math.round(r * 255), Math.round(g * 255), Math.round(b * 255)];
  }

  function rgbToHex(r, g, b) {
    return "#" + [r, g, b].map((x) => Math.max(0, Math.min(255, x)).toString(16).padStart(2, "0")).join("");
  }

  function hexToRgb(hex) {
    const clean = (hex || "").replace("#", "");
    if (clean.length !== 6) return [180, 123, 22];
    return [parseInt(clean.slice(0, 2), 16), parseInt(clean.slice(2, 4), 16), parseInt(clean.slice(4, 6), 16)];
  }

  function buildAccessiblePalette(r, g, b, name) {
    let [h, s, l] = rgbToHsl(r, g, b);
    let rgb = [r, g, b];
    if (contrastWithWhite(r, g, b) < 4.5) {
      for (let step = 1; step <= 18; step++) {
        const candL = Math.max(0.18, l - step * 0.04);
        const cand = hslToRgb(h, s, candL);
        if (contrastWithWhite(cand[0], cand[1], cand[2]) >= 4.5) {
          rgb = cand;
          l = candL;
          break;
        }
      }
    }
    const soft = hslToRgb(h, Math.min(s, 0.65), 0.94);
    const dark = hslToRgb(h, s, Math.max(0.14, l * 0.78));
    return {
      name: name || "Logo Match",
      primary: rgbToHex(rgb[0], rgb[1], rgb[2]),
      soft: rgbToHex(soft[0], soft[1], soft[2]),
      dark: rgbToHex(dark[0], dark[1], dark[2]),
      on_primary: "#ffffff",
    };
  }

  window.applyLivePalette = function (hex, btnEl, hiddenInputId) {
    const input = document.getElementById(hiddenInputId);
    if (input) input.value = hex;

    document.querySelectorAll(".palette-swatch").forEach((el) => el.classList.remove("selected"));
    if (btnEl) btnEl.classList.add("selected");

    const [r, g, b] = hexToRgb(hex);
    const pal = buildAccessiblePalette(r, g, b);
    const root = document.documentElement.style;
    root.setProperty("--primary", pal.primary);
    root.setProperty("--primary-dark", pal.dark);
    root.setProperty("--primary-soft", pal.soft);
    root.setProperty("--on-primary", pal.on_primary);
    root.setProperty("--accent-gold", pal.primary);
  };

  window.initLogoPalettePicker = function (opts) {
    const fileInput = document.getElementById(opts.fileInputId);
    if (!fileInput) return;

    fileInput.addEventListener("change", (e) => {
      const file = e.target.files && e.target.files[0];
      if (!file) return;

      const reader = new FileReader();
      reader.onload = function (ev) {
        const img = new Image();
        img.onload = function () {
          // Show live preview immediately
          const preview = document.getElementById(opts.previewImgId);
          const previewWrap = document.getElementById(opts.previewWrapId);
          if (preview) preview.src = ev.target.result;
          if (previewWrap) previewWrap.classList.remove("hidden");

          // Extract dominant non-neutral colors via 64x64 canvas
          const canvas = document.createElement("canvas");
          canvas.width = 64;
          canvas.height = 64;
          const ctx = canvas.getContext("2d");
          ctx.fillStyle = "#ffffff";
          ctx.fillRect(0, 0, 64, 64);
          ctx.drawImage(img, 0, 0, 64, 64);

          const data = ctx.getImageData(0, 0, 64, 64).data;
          const buckets = new Map();
          for (let i = 0; i < data.length; i += 4) {
            const r = data[i], g = data[i + 1], b = data[i + 2], a = data[i + 3];
            if (a < 128) continue;
            const [h, s, l] = rgbToHsl(r, g, b);
            if (l > 0.90 || l < 0.08 || s < 0.18) continue;
            const key = `${Math.round(h * 18)}-${Math.round(s * 4)}-${Math.round(l * 4)}`;
            const entry = buckets.get(key) || { count: 0, r: 0, g: 0, b: 0, h };
            entry.count += 1;
            entry.r += r;
            entry.g += g;
            entry.b += b;
            buckets.set(key, entry);
          }

          const sorted = Array.from(buckets.values()).sort((a, b) => b.count - a.count);
          const suggestions = [];
          const seenHues = [];
          for (const item of sorted) {
            if (seenHues.some((sh) => Math.min(Math.abs(item.h - sh), 1 - Math.abs(item.h - sh)) < 0.09)) {
              continue;
            }
            seenHues.push(item.h);
            const avgR = Math.round(item.r / item.count);
            const avgG = Math.round(item.g / item.count);
            const avgB = Math.round(item.b / item.count);
            suggestions.push(buildAccessiblePalette(avgR, avgG, avgB, `Logo Match ${suggestions.length + 1}`));
            if (suggestions.length >= 3) break;
          }

          const container = document.getElementById(opts.suggestedContainerId);
          const section = document.getElementById(opts.suggestedSectionId);
          if (container && section) {
            container.innerHTML = "";
            if (suggestions.length > 0) {
              suggestions.forEach((p, idx) => {
                const btn = document.createElement("button");
                btn.type = "button";
                btn.className = "palette-swatch" + (idx === 0 ? " selected" : "");
                btn.innerHTML = `<span class="palette-dot" style="background:${p.primary}"></span><span>${p.name}</span>`;
                btn.onclick = () => window.applyLivePalette(p.primary, btn, opts.hiddenInputId);
                container.appendChild(btn);
                if (idx === 0) window.applyLivePalette(p.primary, btn, opts.hiddenInputId);
              });
              section.classList.remove("hidden");
            }
          }
        };
        img.src = ev.target.result;
      };
      reader.readAsDataURL(file);
    });
  };
})();
