/* TableJudger 的吉祥物：裁判柴犬。
   shibaSVG(mood, size) 回傳一段 SVG 字串，可以直接放進 innerHTML。
   mood：idle 坐著、wave 打招呼、read 看規則書、think 思考、happy 開心、confused 困惑。
   顏色用 CSS 變數 --shiba-*（深淺主題各一組）；各部位的動畫寫在 style.css 的「柴犬」段落，
   系統設定「減少動態效果」時會全部停住。 */
(function () {
  "use strict";

  const MOODS = ["idle", "wave", "read", "think", "happy", "confused"];
  let uid = 0;

  // 座標都在 120×120 的畫布上：頭在上半部，坐姿身體在下半部，捲尾巴在右後方
  const HEAD = "M60 21C79 21 93 33 95 50C97 65 81 75 60 75C39 75 23 65 25 50C27 33 41 21 60 21Z";
  const EAR_L = "M28.5 41C25 29 26 16 30.5 9.5C38.5 12.5 46.5 19.5 52 27Z";
  const EAR_L_IN = "M32.8 34.5C31 27 31.4 19.6 33.6 15.2C38.2 18 42.6 21.9 45.8 26.4Z";
  const EAR_R = "M91.5 41C95 29 94 16 89.5 9.5C81.5 12.5 73.5 19.5 68 27Z";
  const EAR_R_IN = "M87.2 34.5C89 27 88.6 19.6 86.4 15.2C81.8 18 77.4 21.9 74.2 26.4Z";
  // 白色的「裏白」：臉頰與嘴邊。畫大一點再用頭的形狀裁切，邊緣才會剛好貼齊臉的輪廓
  const MASK = "M18 57C26 49 40 50.5 48 56.5C52 59.5 55 55.2 60 55.2C65 55.2 68 59.5 72 56.5C80 50.5 94 49 102 57V82H18Z";
  const BODY = "M40 66C35 79 33 95 35 107C36.5 112 45 113.5 60 113.5C75 113.5 83.5 112 85 107C87 95 85 79 80 66Z";
  const BIB = "M48 70C45.5 83 48.5 98 60 104.5C71.5 98 74.5 83 72 70Z";
  const TAIL = "M83 100C76 87 83 74 95.5 76C106.5 78 106 93 96.5 94C90.5 94.6 89.5 87.5 94.6 86.4";
  const TAIL_IN = "M96.5 94C90.5 94.6 89.5 87.5 94.6 86.4";
  const ARM = "M80 88C92 84 100 75 101 64.5";
  const NOSE = "M55 58.6C57.5 56.7 62.5 56.7 65 58.6C64.2 61.8 62 63.3 60 63.3C58 63.3 55.8 61.8 55 58.6Z";
  const SPARK = "M0-5C.9-.9.9-.9 5 0C.9.9.9.9 0 5C-.9.9-.9.9-5 0C-.9-.9-.9-.9 0-5Z";

  const WHISTLE =
    `<g class="s-whistle">` +
    `<path class="s-st-cord" stroke-width="2.6" d="M45 71Q60 88 75 71"/>` +
    `<path class="s-brass s-ln" stroke-width="1.6" d="M59 82.4H69.4A1.6 1.6 0 0 1 71 84V86.4A1.6 1.6 0 0 1 69.4 88H62Z"/>` +
    `<circle class="s-brass s-ln" stroke-width="1.6" cx="58.6" cy="88" r="5.2"/>` +
    `<circle class="s-ink" cx="58.6" cy="88" r="1.5"/>` +
    `<path class="s-st-white" stroke-width="1.2" opacity=".75" d="M55.6 86.2Q56.4 84.6 58 84.3"/>` +
    `</g>`;

  const BOOK =
    `<g class="s-book">` +
    `<path class="s-cover s-ln" stroke-width="2" d="M36.5 85.5L60 89.5L83.5 85.5V104.6L60 108.6L36.5 104.6Z"/>` +
    `<path class="s-page s-ln" stroke-width="1.5" d="M39.4 86.6L60 90.3V106.2L39.4 102.5Z"/>` +
    `<path class="s-page s-ln" stroke-width="1.5" d="M80.6 86.6L60 90.3V106.2L80.6 102.5Z"/>` +
    `<path class="s-st-soft" stroke-width="1.2" d="M43.5 91.6L56 93.9M43.5 95.4L56 97.7M43.5 99.2L52.5 100.9M64 93.9L76.5 91.6M64 97.7L76.5 95.4M64 101.5L73 99.8"/>` +
    // 翻頁：右頁沿著書背翻到左邊
    `<g class="s-flip"><path class="s-page s-ln" stroke-width="1.5" d="M80.6 86.6L60 90.3V106.2L80.6 102.5Z"/></g>` +
    `<ellipse class="s-cream s-ln" stroke-width="1.8" cx="40.5" cy="101.5" rx="5.4" ry="4.2"/>` +
    `<ellipse class="s-cream s-ln" stroke-width="1.8" cx="79.5" cy="101.5" rx="5.4" ry="4.2"/>` +
    `</g>`;

  function eyes(mood) {
    if (mood === "happy") {
      return `<path class="s-st-ink" stroke-width="2.6" d="M43 49.6Q47 44.4 51 49.6M69 49.6Q73 44.4 77 49.6"/>`;
    }
    if (mood === "confused") {
      return `<circle class="s-ink" cx="47" cy="48.6" r="2.7"/><circle class="s-ink" cx="73" cy="48.6" r="2.7"/>`;
    }
    const dy = mood === "think" ? -1.6 : mood === "read" ? 1.8 : 0;
    const ry = mood === "read" ? 3.3 : 4.4;
    return [47, 73]
      .map(
        (x) =>
          `<ellipse class="s-ink" cx="${x}" cy="${48 + dy}" rx="3.7" ry="${ry}"/>` +
          `<circle class="s-white" cx="${x + 1.4}" cy="${46.5 + dy}" r="1.3"/>`
      )
      .join("");
  }

  function mouth(mood) {
    const stem = `<path class="s-st-ink" stroke-width="1.9" d="M60 63.3V65"/>`;
    if (mood === "happy") {
      return (
        `<path class="s-ink" d="M54.6 64.6Q60 73.4 65.4 64.6Q60 66.4 54.6 64.6Z"/>` +
        `<path class="s-tongue" d="M57.2 68.6Q60 72.4 62.8 68.6Q60 67.5 57.2 68.6Z"/>`
      );
    }
    if (mood === "think") return stem + `<ellipse class="s-ink" cx="60" cy="67.2" rx="1.8" ry="2.1"/>`;
    if (mood === "confused") return `<path class="s-st-ink" stroke-width="1.9" d="M54.4 66.2q1.4-1.7 2.8 0t2.8 0t2.8 0t2.8 0"/>`;
    return stem + `<path class="s-st-ink" stroke-width="1.9" d="M54.6 64.6C55.8 67.7 58.8 67.9 60 65C61.2 67.9 64.2 67.7 65.4 64.6"/>`;
  }

  function extras(mood) {
    if (mood === "think") {
      return (
        `<g class="s-dots">` +
        [99, 106.5, 114].map((x, i) => `<circle class="s-mark s-dot" style="animation-delay:${i * 0.2}s" cx="${x}" cy="16" r="2.7"/>`).join("") +
        `</g>`
      );
    }
    if (mood === "confused") {
      return `<text class="s-q" x="101" y="26" font-size="24" font-weight="900" text-anchor="middle">?</text>`;
    }
    if (mood === "happy") {
      // 位置放在外層 g：CSS 動畫會蓋掉元素自己的 transform 屬性
      return (
        `<g transform="translate(103 20)"><path class="s-brass s-spark" d="${SPARK}"/></g>` +
        `<g transform="translate(16 26) scale(.75)"><path class="s-brass s-spark" style="animation-delay:.5s" d="${SPARK}"/></g>`
      );
    }
    return "";
  }

  /** size：像素；不給就由 CSS 決定大小（.shiba 預設 120px）。 */
  function shibaSVG(mood, size) {
    mood = MOODS.includes(mood) ? mood : "idle";
    // 全站的 svg 規則把寬高固定成 24px，所以大小要寫在 style 裡才蓋得過
    const sizing = size ? ` style="width:${size}px;height:${size}px"` : "";
    const clip = "shc" + ++uid; // 每隻柴犬用自己的裁切路徑 id，畫面上同時有好幾隻也不會互相影響
    const wave = mood === "wave";

    const head =
      `<g class="s-head">` +
      `<g class="s-ear-l"><path class="s-fur s-ln" stroke-width="2.2" d="${EAR_L}"/><path class="s-ear" d="${EAR_L_IN}"/></g>` +
      `<g class="s-ear-r"><path class="s-fur s-ln" stroke-width="2.2" d="${EAR_R}"/><path class="s-ear" d="${EAR_R_IN}"/></g>` +
      `<path class="s-fur" d="${HEAD}"/>` +
      `<path class="s-cream" clip-path="url(#${clip})" d="${MASK}"/>` +
      `<path class="s-outline" stroke-width="2.2" d="${HEAD}"/>` +
      // 柴犬招牌的「麻呂眉」：眼睛上方兩個淺色小點
      `<ellipse class="s-cream" cx="46.5" cy="38.6" rx="3.4" ry="2.3" transform="rotate(-12 46.5 38.6)"/>` +
      `<ellipse class="s-cream" cx="73.5" cy="38.6" rx="3.4" ry="2.3" transform="rotate(12 73.5 38.6)"/>` +
      `<ellipse class="s-blush" cx="38.5" cy="60.5" rx="5" ry="2.8"/><ellipse class="s-blush" cx="81.5" cy="60.5" rx="5" ry="2.8"/>` +
      `<g class="s-eyes">${eyes(mood)}</g>` +
      `<path class="s-ink" d="${NOSE}"/><ellipse class="s-white" opacity=".7" cx="58.2" cy="58.4" rx="1.6" ry=".9"/>` +
      mouth(mood) +
      `</g>`;

    const body =
      `<g class="s-tail">` +
      `<path class="s-st-line" stroke-width="12.4" d="${TAIL}"/>` +
      `<path class="s-st-fur" stroke-width="8.2" d="${TAIL}"/>` +
      `<path class="s-st-cream" stroke-width="3.2" d="${TAIL_IN}"/>` +
      `</g>` +
      `<path class="s-fur s-ln" stroke-width="2.2" d="${BODY}"/>` +
      `<path class="s-cream" d="${BIB}"/>` +
      `<ellipse class="s-cream s-ln" stroke-width="1.9" cx="49" cy="110" rx="7.5" ry="4.2"/>` +
      (wave ? "" : `<ellipse class="s-cream s-ln" stroke-width="1.9" cx="71" cy="110" rx="7.5" ry="4.2"/>`) +
      WHISTLE +
      (wave
        ? `<g class="s-arm"><path class="s-st-line" stroke-width="12.4" d="${ARM}"/><path class="s-st-fur" stroke-width="8.2" d="${ARM}"/>` +
          `<circle class="s-cream s-ln" stroke-width="2" cx="101.5" cy="61" r="5.8"/></g>`
        : "") +
      (mood === "read" ? BOOK : "");

    return (
      `<svg class="shiba is-${mood}" viewBox="0 0 120 120"${sizing} aria-hidden="true" focusable="false">` +
      `<defs><clipPath id="${clip}"><path d="${HEAD}"/></clipPath></defs>` +
      `<g class="s-all">${body}${head}</g>${extras(mood)}` +
      `</svg>`
    );
  }

  window.shibaSVG = shibaSVG;
  window.SHIBA_MOODS = MOODS;
})();
