// Layout "radar": circulo com a cidade no centro, aneis de distancia e os avioes como pontos com seta no rumo.
//
// JSON (o backend ja manda tudo projetado; a placa so desenha):
//   {"layout":"radar","title","center":"Cidade",
//    "rings":[{"r":333,"label":"17 km"},...],              r de 0 a 1000 (1000 = borda)
//    "planes":[{"id","x","y","hdg","state","label"}],     x/y de -1000 a 1000, norte para cima, y para baixo
//    "lines":["2 avioes","Mais perto:",...],               texto da coluna da direita
//    "buttons":[{"id","label"}], "alert":bool}
// Tocar num aviao manda {"action":"detail","value":id}.
//
// Tudo e desenhado num unico objeto (LV_EVENT_DRAW_MAIN): poucos objetos = pouca memoria da LVGL.
#include "app.h"

static constexpr int MAX_PLANES = 16, MAX_RINGS = 4;
static constexpr uint32_t C_RING = 0x2E5D3A, C_RING_TXT = 0x5E8F6A, C_TXT = 0xE0E0E0;

struct Plane {
  int16_t x, y, hdg;  // hdg < 0 = sem rumo
  uint32_t color;
  char id[12];
  char label[10];
};
static Plane planes[MAX_PLANES];
static int nPlanes = 0;
static struct {
  int16_t r;
  char label[12];
} rings[MAX_RINGS];
static int nRings = 0;
static char centerName[24];

static uint32_t planeColor(const char* s) {
  if (s && !strcmp(s, "warn")) return 0xFFB300;
  if (s && !strcmp(s, "off")) return 0x757575;
  return 0x4FC3F7;
}

static void text(lv_layer_t* layer, const char* t, int x, int y, uint32_t color, lv_text_align_t align, int w = 80) {
  lv_draw_label_dsc_t d;
  lv_draw_label_dsc_init(&d);
  d.text = t;
  d.font = &font_pt_12;
  d.color = lv_color_hex(color);
  d.align = align;
  int x1 = align == LV_TEXT_ALIGN_CENTER ? x - w / 2 : align == LV_TEXT_ALIGN_RIGHT ? x - w : x;
  lv_area_t a = {(int32_t)x1, (int32_t)y, (int32_t)(x1 + w - 1), (int32_t)(y + 18)};
  lv_draw_label(layer, &d, &a);
}

static void line(lv_layer_t* layer, float x1, float y1, float x2, float y2, uint32_t color, int w) {
  lv_draw_line_dsc_t d;
  lv_draw_line_dsc_init(&d);
  d.p1.x = x1;
  d.p1.y = y1;
  d.p2.x = x2;
  d.p2.y = y2;
  d.width = w;
  d.color = lv_color_hex(color);
  d.round_start = d.round_end = 1;
  lv_draw_line(layer, &d);
}

static void dot(lv_layer_t* layer, int x, int y, int r, uint32_t color) {
  lv_draw_rect_dsc_t d;
  lv_draw_rect_dsc_init(&d);
  d.bg_color = lv_color_hex(color);
  d.radius = LV_RADIUS_CIRCLE;
  lv_area_t a = {x - r, y - r, x + r, y + r};
  lv_draw_rect(layer, &d, &a);
}

static void drawRadar(lv_event_t* e) {
  lv_obj_t* obj = (lv_obj_t*)lv_event_get_target(e);
  lv_layer_t* layer = lv_event_get_layer(e);
  lv_area_t c;
  lv_obj_get_coords(obj, &c);
  int cx = (c.x1 + c.x2) / 2, cy = (c.y1 + c.y2) / 2;
  int R = (LV_MIN(lv_area_get_width(&c), lv_area_get_height(&c)) - 4) / 2;

  // cruz N-S / L-O e aneis
  line(layer, cx, cy - R, cx, cy + R, 0x1B3322, 1);
  line(layer, cx - R, cy, cx + R, cy, 0x1B3322, 1);
  for (int i = 0; i < nRings; i++) {
    int r = R * rings[i].r / 1000;
    lv_draw_arc_dsc_t a;
    lv_draw_arc_dsc_init(&a);
    a.center.x = cx;
    a.center.y = cy;
    a.radius = r;
    a.start_angle = 0;
    a.end_angle = 360;
    a.width = i == nRings - 1 ? 2 : 1;
    a.color = lv_color_hex(C_RING);
    lv_draw_arc(layer, &a);
    // rotulo logo abaixo do anel, sobre o eixo norte (o "N" fica no anel de fora)
    if (i < nRings - 1) text(layer, rings[i].label, cx + 3, cy - r + 1, C_RING_TXT, LV_TEXT_ALIGN_LEFT, 64);
  }
  text(layer, "N", cx, cy - R + 2, C_RING_TXT, LV_TEXT_ALIGN_CENTER, 16);
  if (nRings) text(layer, rings[nRings - 1].label, cx + R, cy + R - 16, C_RING_TXT, LV_TEXT_ALIGN_RIGHT, 64);  // raio total

  // cidade no centro
  dot(layer, cx, cy, 3, 0xFFFFFF);
  text(layer, centerName, cx, cy + 4, 0x9E9E9E, LV_TEXT_ALIGN_CENTER, 2 * R - 20);

  // avioes: do mais longe para o mais perto (o mais perto fica por cima)
  for (int i = nPlanes - 1; i >= 0; i--) {
    const Plane& p = planes[i];
    int x = cx + R * p.x / 1000, y = cy + R * p.y / 1000;
    if (p.hdg >= 0) {
      float rad = p.hdg * (float)M_PI / 180.0f, sx = sinf(rad), sy = -cosf(rad);
      float tx = x + 11 * sx, ty = y + 11 * sy;  // ponta da seta
      line(layer, x, y, tx, ty, p.color, 2);
      // cabeca da seta: duas abas a +-150 graus da direcao
      for (int s = -1; s <= 1; s += 2) {
        float a = rad + s * 2.6f;
        line(layer, tx, ty, tx + 5 * sinf(a), ty - 5 * cosf(a), p.color, 2);
      }
    }
    dot(layer, x, y, 3, p.color);
  }

  // nomes, do mais perto para o mais longe; pula o que encostaria num nome ja escrito (ou na cidade)
  lv_area_t used[MAX_PLANES + 1];
  int nUsed = 0;
  int cw = lv_text_get_width(centerName, strlen(centerName), &font_pt_12, 0);
  used[nUsed++] = {(int32_t)(cx - cw / 2), (int32_t)(cy + 4), (int32_t)(cx + cw / 2), (int32_t)(cy + 20)};
  for (int i = 0; i < nPlanes; i++) {
    const Plane& p = planes[i];
    if (!p.label[0]) continue;
    int x = cx + R * p.x / 1000, y = cy + R * p.y / 1000;
    int w = lv_text_get_width(p.label, strlen(p.label), &font_pt_12, 0);
    bool left = x > cx + R / 3;  // perto da borda direita: nome a esquerda do ponto
    lv_area_t box = {(int32_t)(left ? x - 6 - w : x + 6), (int32_t)(y + 2), (int32_t)(left ? x - 6 : x + 6 + w),
                     (int32_t)(y + 18)};
    bool clash = false;
    for (int k = 0; k < nUsed && !clash; k++) clash = box.x1 <= used[k].x2 && used[k].x1 <= box.x2 && box.y1 <= used[k].y2 && used[k].y1 <= box.y2;
    if (clash) continue;
    used[nUsed++] = box;
    text(layer, p.label, left ? x - 6 : x + 6, y + 2, C_TXT, left ? LV_TEXT_ALIGN_RIGHT : LV_TEXT_ALIGN_LEFT, 70);
  }
}

static void radarClicked(lv_event_t* e) {
  lv_obj_t* obj = (lv_obj_t*)lv_event_get_target(e);
  lv_point_t pt;
  lv_indev_get_point(lv_indev_active(), &pt);
  lv_area_t c;
  lv_obj_get_coords(obj, &c);
  int cx = (c.x1 + c.x2) / 2, cy = (c.y1 + c.y2) / 2;
  int R = (LV_MIN(lv_area_get_width(&c), lv_area_get_height(&c)) - 4) / 2;
  int best = -1, bestD = 22 * 22;  // dedo: aceita ate ~22 px do ponto
  for (int i = 0; i < nPlanes; i++) {
    int dx = cx + R * planes[i].x / 1000 - pt.x, dy = cy + R * planes[i].y / 1000 - pt.y;
    if (dx * dx + dy * dy < bestD) bestD = dx * dx + dy * dy, best = i;
  }
  if (best >= 0) backend_send_action("detail", planes[best].id);
}

lv_obj_t* radar_build(JsonObjectConst d, lv_obj_t* parent, int areaH) {
  nRings = nPlanes = 0;
  for (JsonObjectConst r : d["rings"].as<JsonArrayConst>()) {
    if (nRings >= MAX_RINGS) break;
    rings[nRings].r = constrain(r["r"] | 1000, 50, 1000);
    strlcpy(rings[nRings].label, r["label"] | "", sizeof rings[0].label);
    nRings++;
  }
  for (JsonObjectConst p : d["planes"].as<JsonArrayConst>()) {
    if (nPlanes >= MAX_PLANES) break;
    Plane& q = planes[nPlanes++];
    q.x = constrain(p["x"] | 0, -1000, 1000);
    q.y = constrain(p["y"] | 0, -1000, 1000);
    q.hdg = p["hdg"].isNull() ? -1 : ((p["hdg"].as<int>() % 360) + 360) % 360;
    q.color = planeColor(p["state"]);
    strlcpy(q.id, p["id"] | "", sizeof q.id);
    strlcpy(q.label, p["label"] | "", sizeof q.label);
  }
  strlcpy(centerName, d["center"] | "", sizeof centerName);

  int side = areaH;  // circulo quadrado a esquerda, do tamanho da altura util
  lv_obj_t* radar = lv_obj_create(parent);
  lv_obj_remove_style_all(radar);
  lv_obj_set_size(radar, side, side);
  lv_obj_align(radar, LV_ALIGN_LEFT_MID, 0, 0);
  lv_obj_add_flag(radar, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_add_event_cb(radar, drawRadar, LV_EVENT_DRAW_MAIN, nullptr);
  lv_obj_add_event_cb(radar, radarClicked, LV_EVENT_CLICKED, nullptr);

  // coluna da direita: texto em cima, botoes (ui.cpp) embaixo
  lv_obj_t* col = lv_obj_create(parent);
  lv_obj_remove_style_all(col);
  lv_obj_remove_flag(col, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_set_size(col, lv_display_get_horizontal_resolution(nullptr) - 16 - side - 6, side);  // conteudo tem 8 px de margem
  lv_obj_align(col, LV_ALIGN_RIGHT_MID, 0, 0);
  lv_obj_set_flex_flow(col, LV_FLEX_FLOW_COLUMN);
  lv_obj_set_style_pad_row(col, 1, 0);
  int n = 0;
  for (const char* t : d["lines"].as<JsonArrayConst>()) {
    if (++n > 7) break;
    lv_obj_t* l = lv_label_create(col);
    lv_label_set_text(l, t ? t : "");
    lv_obj_set_width(l, LV_PCT(100));
    lv_label_set_long_mode(l, LV_LABEL_LONG_DOT);
    lv_obj_set_style_text_font(l, n == 1 ? &font_pt_16 : &font_pt_12, 0);
    lv_obj_set_style_text_color(l, lv_color_hex(n == 2 ? 0x9E9E9E : 0xFFFFFF), 0);
  }
  return col;
}
