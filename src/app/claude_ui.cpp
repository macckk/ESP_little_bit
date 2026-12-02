// Layouts do app "Claude" (backend/app/apps/claude_app.py).
//
// "agents": grade de cartoes, um por projeto, com o Claude em pixel art tingido na cor do projeto.
//   {"layout":"agents","title","sprite":"claude",
//    "cards":[{"name","sub","n","s":"work|attn|done|idle|sleep","hue":0..359,"bar":0..100}]}
//   O sprite muda com o estado (trabalhando, alerta, feliz, normal piscando, dormindo e apagado).
//
// "bars": barras de uso (limite de 5 h / semana) e linhas de texto.
//   {"layout":"bars","title","bars":[{"label","pct","left","right","color":"#RRGGBB"}],
//    "lines":[{"text","color"}]}
//
// As abas embaixo sao os "buttons" com "tabs":true (ui.cpp).
#include "app.h"

static constexpr int MAX_CARDS = 12, CARD_W = 96, CARD_H = 80, GAP = 8;
static constexpr uint32_t C_CARD = 0x1E1E1E, C_BORDER = 0x2C2C2C, C_TXT = 0xFFFFFF, C_DIM = 0x9E9E9E;

enum CardState : uint8_t { CS_SLEEP, CS_IDLE, CS_WORK, CS_ATTN, CS_DONE };

struct Card {
  CardState st;
  uint8_t bar;
  uint32_t pal[16];  // paleta do sprite ja tingida
  uint32_t barColor;
};
static Card cards[MAX_CARDS];
static int nCards = 0;
static SpritePack pack;
static uint32_t packGen = 0;
static uint8_t bodyIdx = 1;  // cor mais usada no quadro normal (o "corpo"): vira a cor da barra
static lv_timer_t* animTimer = nullptr;
static lv_obj_t* cardObjs[MAX_CARDS];
static int32_t savedScroll = 0;

// ------------------------------------------------------------ cores

static uint32_t hsvShift(uint32_t rgb, int hue, float satMul, float valMul) {
  float r = ((rgb >> 16) & 0xFF) / 255.f, g = ((rgb >> 8) & 0xFF) / 255.f, b = (rgb & 0xFF) / 255.f;
  float mx = fmaxf(r, fmaxf(g, b)), mn = fminf(r, fminf(g, b)), d = mx - mn;
  float h = 0;
  if (d > 0) {
    if (mx == r) h = 60 * fmodf((g - b) / d, 6);
    else if (mx == g) h = 60 * ((b - r) / d + 2);
    else h = 60 * ((r - g) / d + 4);
  }
  float s = mx > 0 ? d / mx : 0, v = mx;
  h = fmodf(h + hue + 360, 360);
  s = fminf(1, s * satMul);
  v = fminf(1, v * valMul);
  float c = v * s, x = c * (1 - fabsf(fmodf(h / 60, 2) - 1)), m = v - c;
  float rr, gg, bb;
  if (h < 60) rr = c, gg = x, bb = 0;
  else if (h < 120) rr = x, gg = c, bb = 0;
  else if (h < 180) rr = 0, gg = c, bb = x;
  else if (h < 240) rr = 0, gg = x, bb = c;
  else if (h < 300) rr = x, gg = 0, bb = c;
  else rr = c, gg = 0, bb = x;
  return ((uint32_t)((rr + m) * 255 + .5f) << 16) | ((uint32_t)((gg + m) * 255 + .5f) << 8) |
         (uint32_t)((bb + m) * 255 + .5f);
}

static uint32_t hexColor(const char* s, uint32_t def) {
  if (!s || *s != '#' || strlen(s) != 7) return def;
  return strtoul(s + 1, nullptr, 16);
}

static CardState parseState(const char* s) {
  if (!s) return CS_SLEEP;
  if (!strcmp(s, "work")) return CS_WORK;
  if (!strcmp(s, "attn")) return CS_ATTN;
  if (!strcmp(s, "done")) return CS_DONE;
  if (!strcmp(s, "idle")) return CS_IDLE;
  return CS_SLEEP;
}

// ------------------------------------------------------------ sprite

static void ensurePack(const char* name) {
  if (pack.data && !strcmp(pack.name, name) && packGen == sprites_generation()) return;
  sprites_free(pack);
  packGen = sprites_generation();
  if (!sprites_load(name, pack)) return;
  // corpo = indice mais usado no quadro 0
  uint16_t count[16] = {};
  const int stride = (pack.w + 1) / 2;
  for (int i = 0; i < stride * pack.h; i++) {
    count[pack.data[i] >> 4]++;
    count[pack.data[i] & 0x0F]++;
  }
  bodyIdx = 1;
  for (int k = 2; k < 16; k++)
    if (count[k] > count[bodyIdx]) bodyIdx = k;
}

static int frameFor(uint8_t role) {
  int f = sprites_frame_for(pack, role);
  if (f < 0 && role == SPR_SLEEP) f = sprites_frame_for(pack, SPR_BLINK);
  return f < 0 ? 0 : f;
}

static void drawPack(lv_layer_t* L, const Card& c, int frame, int x0, int y0) {
  if (!pack.data || frame < 0 || frame >= pack.nframes) return;
  const int stride = (pack.w + 1) / 2;
  const uint8_t* fr = pack.data + (size_t)frame * stride * pack.h;
  auto px = [&](const uint8_t* row, int x) { return (uint8_t)((row[x / 2] >> (x % 2 ? 0 : 4)) & 0x0F); };
  lv_draw_rect_dsc_t d;
  lv_draw_rect_dsc_init(&d);
  for (int y = 0; y < pack.h; y++) {
    const uint8_t* row = fr + y * stride;
    int x = 0;
    while (x < pack.w) {
      uint8_t v = px(row, x);
      int x2 = x + 1;
      while (x2 < pack.w && px(row, x2) == v) x2++;
      if (v) {
        d.bg_color = lv_color_hex(c.pal[v]);
        lv_area_t a = {x0 + x, y0 + y, x0 + x2 - 1, y0 + y};
        lv_draw_rect(L, &d, &a);
      }
      x = x2;
    }
  }
}

// ------------------------------------------------------------ cartoes

static void cardDraw(lv_event_t* e) {
  int i = (int)(intptr_t)lv_event_get_user_data(e);
  if (i < 0 || i >= nCards) return;
  const Card& c = cards[i];
  lv_obj_t* obj = (lv_obj_t*)lv_event_get_target(e);
  lv_layer_t* L = lv_event_get_layer(e);
  lv_area_t a;
  lv_obj_get_coords(obj, &a);
  uint32_t t = lv_tick_get();

  uint8_t role = SPR_NORMAL;
  int dy = 0;
  switch (c.st) {
    case CS_WORK:
      role = SPR_WORK;
      dy = (t / 300) % 2;  // balanca de leve
      break;
    case CS_ATTN:
      role = (t / 400) % 2 ? SPR_ALERT : SPR_NORMAL;
      dy = (t / 200) % 2 ? -2 : 0;  // pulinhos
      break;
    case CS_DONE:
      role = SPR_HAPPY;
      break;
    case CS_IDLE:
      role = (t % 3700) < 160 ? SPR_BLINK : SPR_NORMAL;
      break;
    default:
      role = SPR_SLEEP;
  }
  if (pack.data) {
    int x0 = a.x1 + (lv_area_get_width(&a) - pack.w) / 2;
    drawPack(L, c, frameFor(role), x0, a.y1 + 4 + dy);
  }

  // barra: parte dos tokens do periodo
  if (c.bar > 0) {
    lv_draw_rect_dsc_t d;
    lv_draw_rect_dsc_init(&d);
    d.bg_color = lv_color_hex(c.barColor);
    d.radius = 2;
    int w = LV_MAX(4, (lv_area_get_width(&a) - 16) * c.bar / 100);
    lv_area_t b = {a.x1 + 8, a.y2 - 6, a.x1 + 8 + w - 1, a.y2 - 4};
    lv_draw_rect(L, &d, &b);
  }
}

static void animCb(lv_timer_t*) {
  for (int i = 0; i < nCards; i++)
    if (cardObjs[i] && cards[i].st != CS_SLEEP && cards[i].st != CS_DONE) lv_obj_invalidate(cardObjs[i]);
}

static void gridEvent(lv_event_t* e) {
  lv_obj_t* grid = (lv_obj_t*)lv_event_get_target(e);
  if (lv_event_get_code(e) == LV_EVENT_SCROLL_END) {
    savedScroll = lv_obj_get_scroll_y(grid);
  } else if (lv_event_get_code(e) == LV_EVENT_DELETE) {
    if (animTimer) lv_timer_delete(animTimer);
    animTimer = nullptr;
    for (auto& o : cardObjs) o = nullptr;
    nCards = 0;
  }
}

static lv_obj_t* text(lv_obj_t* parent, const char* s, const lv_font_t* f, uint32_t color) {
  lv_obj_t* l = lv_label_create(parent);
  lv_label_set_text(l, s ? s : "");
  lv_obj_set_style_text_font(l, f, 0);
  lv_obj_set_style_text_color(l, lv_color_hex(color), 0);
  return l;
}

void agents_build(JsonObjectConst d, lv_obj_t* parent, int areaH) {
  ensurePack(d["sprite"] | "claude");

  lv_obj_t* grid = lv_obj_create(parent);
  lv_obj_remove_style_all(grid);
  lv_obj_set_size(grid, LV_PCT(100), areaH);
  lv_obj_set_flex_flow(grid, LV_FLEX_FLOW_ROW_WRAP);
  lv_obj_set_flex_align(grid, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_START);
  lv_obj_set_style_pad_column(grid, GAP, 0);
  lv_obj_set_style_pad_row(grid, GAP, 0);
  lv_obj_set_scroll_dir(grid, LV_DIR_VER);
  lv_obj_set_scrollbar_mode(grid, LV_SCROLLBAR_MODE_ACTIVE);
  lv_obj_add_event_cb(grid, gridEvent, LV_EVENT_SCROLL_END, nullptr);
  lv_obj_add_event_cb(grid, gridEvent, LV_EVENT_DELETE, nullptr);

  nCards = 0;
  for (JsonObjectConst cj : d["cards"].as<JsonArrayConst>()) {
    if (nCards >= MAX_CARDS) break;
    Card& c = cards[nCards];
    c.st = parseState(cj["s"]);
    c.bar = constrain(cj["bar"] | 0, 0, 100);
    int hue = cj["hue"] | 0;
    float sat = c.st == CS_SLEEP ? 0.45f : 1.f, val = c.st == CS_SLEEP ? 0.75f : 1.f;  // parado ha tempo: apagado
    for (int k = 0; k < 16; k++) c.pal[k] = pack.data ? hsvShift(pack.pal[k], hue, sat, val) : 0;
    c.barColor = pack.data ? hsvShift(pack.pal[bodyIdx], hue, 1.f, 1.f) : 0x4FC3F7;

    lv_obj_t* o = lv_obj_create(grid);
    lv_obj_remove_style_all(o);
    lv_obj_remove_flag(o, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(o, LV_OBJ_FLAG_EVENT_BUBBLE);  // arrastar o cartao rola a grade
    lv_obj_set_size(o, CARD_W, CARD_H);
    lv_obj_set_style_bg_color(o, lv_color_hex(C_CARD), 0);
    lv_obj_set_style_bg_opa(o, LV_OPA_COVER, 0);
    lv_obj_set_style_radius(o, 8, 0);
    lv_obj_set_style_border_color(o, lv_color_hex(c.st == CS_ATTN ? 0xFFB300 : C_BORDER), 0);
    lv_obj_set_style_border_width(o, c.st == CS_ATTN ? 2 : 1, 0);
    lv_obj_add_event_cb(o, cardDraw, LV_EVENT_DRAW_MAIN_END, (void*)(intptr_t)nCards);
    cardObjs[nCards] = o;

    lv_obj_t* n = text(o, cj["n"] | "", &font_pt_14, C_DIM);
    lv_obj_align(n, LV_ALIGN_TOP_RIGHT, -5, 2);
    lv_obj_t* name = text(o, cj["name"] | "", &font_pt_14, C_TXT);
    lv_label_set_long_mode(name, LV_LABEL_LONG_DOT);
    lv_obj_set_size(name, CARD_W - 8, 18);  // altura de uma linha: nome longo vira "…" em vez de quebrar
    lv_obj_set_style_text_align(name, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_align(name, LV_ALIGN_TOP_MID, 0, 38);
    uint32_t subColor = c.st == CS_ATTN ? 0xFFB300 : c.st == CS_WORK ? 0x4FC3F7 : C_DIM;
    lv_obj_t* sub = text(o, cj["sub"] | "", &font_pt_14, subColor);
    lv_label_set_long_mode(sub, LV_LABEL_LONG_DOT);
    lv_obj_set_size(sub, CARD_W - 4, 18);
    lv_obj_set_style_text_align(sub, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_align(sub, LV_ALIGN_TOP_MID, 0, 56);
    nCards++;
  }
  for (int i = nCards; i < MAX_CARDS; i++) cardObjs[i] = nullptr;

  lv_obj_update_layout(grid);
  if (savedScroll > 0) lv_obj_scroll_to_y(grid, savedScroll, LV_ANIM_OFF);
  animTimer = lv_timer_create(animCb, 100, nullptr);
}

// ------------------------------------------------------------ barras

void bars_build(JsonObjectConst d, lv_obj_t* parent, int areaH) {
  lv_obj_t* col = lv_obj_create(parent);
  lv_obj_remove_style_all(col);
  lv_obj_set_size(col, LV_PCT(100), areaH);
  lv_obj_set_flex_flow(col, LV_FLEX_FLOW_COLUMN);
  lv_obj_set_style_pad_row(col, 6, 0);
  lv_obj_set_scroll_dir(col, LV_DIR_VER);

  for (JsonObjectConst b : d["bars"].as<JsonArrayConst>()) {
    uint32_t color = hexColor(b["color"], 0x26C6DA);
    lv_obj_t* box = lv_obj_create(col);
    lv_obj_remove_style_all(box);
    lv_obj_remove_flag(box, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_set_size(box, LV_PCT(100), 56);
    lv_obj_set_style_bg_color(box, lv_color_hex(C_CARD), 0);
    lv_obj_set_style_bg_opa(box, LV_OPA_COVER, 0);
    lv_obj_set_style_radius(box, 8, 0);
    lv_obj_set_style_border_color(box, lv_color_hex(C_BORDER), 0);
    lv_obj_set_style_border_width(box, 1, 0);
    lv_obj_set_style_pad_hor(box, 10, 0);

    lv_obj_align(text(box, b["label"] | "", &font_pt_14, C_TXT), LV_ALIGN_TOP_LEFT, 0, 5);
    char pct[8];
    snprintf(pct, sizeof pct, "%d%%", (int)(b["pct"] | 0));
    lv_obj_align(text(box, pct, &font_pt_20, color), LV_ALIGN_TOP_RIGHT, 0, 1);

    lv_obj_t* bar = lv_bar_create(box);
    lv_obj_set_size(bar, 150, 6);
    lv_obj_align(bar, LV_ALIGN_LEFT_MID, 0, 1);
    lv_bar_set_range(bar, 0, 100);
    lv_bar_set_value(bar, constrain(b["pct"] | 0, 0, 100), LV_ANIM_OFF);
    lv_obj_set_style_bg_color(bar, lv_color_hex(0x37474F), LV_PART_MAIN);
    lv_obj_set_style_bg_color(bar, lv_color_hex(color), LV_PART_INDICATOR);

    lv_obj_align(text(box, b["left"] | "", &font_pt_14, C_TXT), LV_ALIGN_BOTTOM_LEFT, 0, -4);
    lv_obj_align(text(box, b["right"] | "", &font_pt_14, C_DIM), LV_ALIGN_BOTTOM_RIGHT, 0, -4);
  }

  for (JsonObjectConst l : d["lines"].as<JsonArrayConst>()) {
    lv_obj_t* t = text(col, l["text"] | "", &font_pt_14, hexColor(l["color"], 0xE0E0E0));
    lv_label_set_long_mode(t, LV_LABEL_LONG_WRAP);
    lv_obj_set_width(t, LV_PCT(100));
  }
}
