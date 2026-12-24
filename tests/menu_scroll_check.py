"""用仿造的背包屏幕检查 runtime/menu_cursor.c 的滚轮滚动，不需要游戏数据。

用法：python tests/menu_scroll_check.py --cc <clang>
"""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
HARNESS = r'''
#include <assert.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdlib.h>
// 仿造的 main 映像：虚表指针只比较地址，静态槽位（ScreenMgr、背包管理器）落在它里面
static uint64_t fake_main[0x3adf000 / 8];
#include "menu_cursor.c"

const int rt_game_version = 143;
static int kbm = 1, logs, frames, odd_reads, nested;
static float mouse_x = 0.5f, mouse_y = 0.5f;
static uint64_t now = 1000000000ull;
const char *cfg_get(const char *key) { (void)key; return NULL; }
int cfg_bool(const char *key) { (void)key; return 0; }
unsigned cfg_version(void) { return 0; }
int ikb_foreground(void) { return 1; }
int input_kbm_last(void) { return kbm; }
int ikb_down(int key) { (void)key; return 0; }
void ikb_cursor_update(void) {}
// nested：读指针时又从别处读了一次手柄，代替另一个线程同时读
int ikb_pointer(float *x, float *y) {
    if (nested) {
        uint64_t b = 0;
        nested = 0, menu_cursor_scroll(-1), menu_cursor_poll(&b);
    }
    *x = mouse_x, *y = mouse_y;
    return 1;
}
int gfx_picture_rect(float r[4]) { r[0] = r[1] = 0, r[2] = r[3] = 1; return 1; }
int mem_guest_readable(uint64_t a, uint64_t n) { (void)n; return a >= 0x10000; }
// 每次看时间过 100 纳秒；odd_reads：再看几次时间后，屏幕的投影从画小图用的换回原样
static void view(float width);
uint64_t plat_now_ns(void) {
    if (odd_reads && !--odd_reads) view(1920);
    return now += 100;
}
void rt_log(const char *fmt, ...) { if (strstr(fmt, "inventory's list is not")) logs++; }

// 12 行 x 2 列的物品，每屏 3 个整行；第 r 行用第 r % PAGES 个行对象，滚出去的行对象换成另一端的行
enum { ITEM_ROWS = 12, COLS = 2, SHOWN = 3, PAGES = 5 };
#define ROW_H 100.0f
static uint64_t mgr[0x90], boxes[8], ctl[16], scr[0x200 / 8], lyt[8], screens[1], pouch_mgr[0x1fcc0 / 8], state[9];
static uint64_t wrap[24], group[8], list[0xe8 / 8], pages[PAGES], page[PAGES][8], page_btn[PAGES][COLS];
static uint64_t node[PAGES][COLS][8], btn[PAGES][COLS][16], pane[PAGES][COLS][24], blyt[PAGES][COLS][8];
static uint64_t row_pane[PAGES][PANE_MTX / 8];
static char name[64] = "Pouch_00";
// 各行对象当前显示第几行；自上次清零以来列表因焦点自己滚动的次数、焦点框没有焦点的帧数
static int page_row[PAGES], extra_rows, bare_frames;
// 列表一帧走剩余距离的多少：60 帧时约一成，30 帧时两成
static float rate = 0.106f;
#define AT(o, off, type) (*(type *)((uint8_t *)(o) + (off)))
#define PTR(p) ((uint64_t)(uintptr_t)(p))

// 游戏的布局：第 r 行画在离列表顶端 r * ROW_H - 当前位置 处
static void layout(void) {
    float pos = AT(list, LST_POS, float);
    int top = (int)(pos / ROW_H);
    for (int r = top; r < top + PAGES; r++) {
        int i = r % PAGES;
        float y = r * ROW_H - pos;
        page_row[i] = r;
        AT(row_pane[i], PANE_Y, float) = (SHOWN - 1) * ROW_H * 0.5f - y;
        AT(page[i], PAGE_SHOWN, uint8_t) = y < -0.01f ? 1 : y + ROW_H > SHOWN * ROW_H + 0.01f ? 2 : 0;
        for (int c = 0; c < COLS; c++) {
            AT(pane[i][c], PANE_MTX + 0xc, float) = c * 200.0f - 100;
            AT(pane[i][c], PANE_MTX + 0x1c, float) = 100 - y;
        }
    }
}
// 屏幕的投影：画面宽 width 个布局单位，1920 是原样
static void view(float width) {
    static uint64_t info[16];
    AT(scr, SCR_DRAW_INFO, uint64_t) = PTR(info);
    for (int i = 0; i < 3; i++) AT(info, DI_VIEW + i * 20, float) = 1;
    AT(info, DI_PROJ, float) = 2 / width, AT(info, DI_PROJ + 20, float) = 2.0f / 1080, AT(info, DI_PROJ + 60, float) = 1;
}
// 第 r 行第 c 列的物品现在用的节点；焦点所在的行，-1 没有焦点
static uint64_t item(int r, int c) { return PTR(node[r % PAGES][c]); }
static int focus_row(void) {
    for (int i = 0; i < PAGES; i++)
        for (int c = 0; c < COLS; c++)
            if (ctl[CTL_ACTIVE / 8] == PTR(node[i][c])) return page_row[i];
    return -1;
}
// 游戏的一帧：列表在滚动且屏幕被等待时焦点框没有焦点；否则处理预约的节点，没有焦点就选第一个完整显示的物品。焦点到了与上次不同、
// 没有完整显示的行时，列表自己再滚一行。然后列表看到 LST_DETACH 后拿掉焦点，当前位置向目标行移动
static void frame(void) {
    uint8_t *st = &AT(list, LST_STATE, uint8_t);
    int32_t *wait = &AT(boxes, BM_WAIT, int32_t), *to = &AT(list, LST_ROW, int32_t);
    float *pos = &AT(list, LST_POS, float);
    if (*pos == *to * ROW_H) *wait = -1;
    if (*wait == -1) {
        if (ctl[CTL_RESERVED / 8]) ctl[CTL_ACTIVE / 8] = ctl[CTL_RESERVED / 8], ctl[CTL_RESERVED / 8] = 0;
        for (int i = 0; i < PAGES && !ctl[CTL_ACTIVE / 8]; i++)
            if (!AT(page[i], PAGE_SHOWN, uint8_t)) ctl[CTL_ACTIVE / 8] = PTR(node[i][0]);
    }
    if (AT(scr, SCR_REQUEST, uint8_t) & 4) {
        uint64_t *last = &AT(list, LST_FOCUS_PAGE, uint64_t);
        for (int i = 0; i < PAGES; i++) {
            if (AT(scr, SCR_RESERVED, uint64_t) != PTR(node[i][0]) && AT(scr, SCR_RESERVED, uint64_t) != PTR(node[i][1]))
                continue;
            int shown = AT(page[i], PAGE_SHOWN, uint8_t);
            if (*last != PTR(page[i]) && shown) *to += shown == 1 ? -1 : 1, extra_rows++;
            *last = PTR(page[i]);
        }
    }
    AT(scr, SCR_REQUEST, uint8_t) = 0;
    float goal = *to * ROW_H;
    if (*pos != goal) {
        if (*st & LST_DETACH) ctl[CTL_ACTIVE / 8] = 0, AT(scr, SCR_RESERVED, uint64_t) = 0, *wait = 0;
        *st &= (uint8_t)~LST_DETACH;
        float step = fabsf(goal - *pos) * rate;
        if (step < 8) step = 8;
        *pos = fabsf(goal - *pos) <= step ? goal : *pos + (goal > *pos ? step : -step);
    }
    layout();
    if (!ctl[CTL_ACTIVE / 8]) bare_frames++;
    now += 16000000, frames++;
}
static void poll(void) { uint64_t b = 0; menu_cursor_poll(&b); assert(!b); }
static int row(void) { return AT(list, LST_ROW, int32_t); }
static int moving(void) { return AT(list, LST_POS, float) != row() * ROW_H; }
static void settle(void) {
    for (int i = 0; i < 100; i++) poll(), frame();
    poll();
    assert(!moving());
}
static void wheel(int notches) { menu_cursor_scroll(notches); poll(); }
// 指针在画面上不动时，它指着的完整显示的行；-1：那里的行没有完整显示，或在两个物品之间
static int row_under(int r) {
    for (int i = 0; i < PAGES; i++) {
        float d = fabsf(AT(pane[i][0], PANE_MTX + 0x1c, float) - (100 - r * ROW_H));
        if (d <= 45 && !AT(page[i], PAGE_SHOWN, uint8_t)) return page_row[i];
    }
    return -1;
}
// 滚到停下，每一帧都检查：指针（屏幕上第 r 行）下有完整显示、下一帧还在的物品时，焦点就换到它上面；焦点不会跟着行对象跳到另一端，
// 画面不会因为焦点多滚。停下后再走两帧：最后一行到停下时才完整显示
static void follow(int r) {
    for (int still = 0; still < 3; still = moving() ? 0 : still + 1) {
        int to = row(), had = focus_row();
        poll();
        int want = row_under(r);
        if (want >= 0 && !page_stays(&(PouchList){PTR(list), 0, 0, 0, AT(list, LST_POS, float), to * ROW_H},
                                     PTR(page[want % PAGES]))) want = -1;
        frame();
        int is = focus_row();
        assert(want < 0 || is == want);
        assert(is < 0 || had < 0 || is == had || is == want);
        assert(row() == to);
    }
}
// 把指针放到屏幕上第 r 行（0 在最上）、第 c 列的物品中央
static void point_at(int r, int c) {
    mouse_x = (c * 200.0f - 100) / 1920 + 0.5f, mouse_y = 0.5f - (100 - r * ROW_H) / 1080;
}

static void build(void) {
    uint64_t base = MOD_MAIN_BASE, vt = base + 0x1000;
    *(uint64_t *)(uintptr_t)(base + SCREEN_MGR_V143) = PTR(mgr);
    *(uint64_t *)(uintptr_t)(base + POUCH_MGR_V143) = PTR(pouch_mgr);
    mgr[0] = vt, AT(mgr, SM_COUNT, int32_t) = 1, AT(mgr, SM_SCREENS, uint64_t) = PTR(screens);
    AT(mgr, SM_BOX_MGR, uint64_t) = PTR(boxes);
    boxes[BM_CONTROLS / 8] = PTR(ctl);
    screens[0] = PTR(scr);
    scr[0] = base + VT_POUCH_SCREEN;
    AT(scr, SCR_LAYOUT, uint64_t) = PTR(lyt), AT(lyt, LYT_NAME, uint64_t) = PTR(name);
    AT(scr, SCR_CTRL, uint64_t) = PTR(state), AT(state, 0x40, uint8_t) = 2;
    AT(scr, SCR_STATE, uint8_t) = SCR_OPENED;
    AT(scr, SCR_POUCH_WRAP, uint64_t) = PTR(wrap);
    wrap[0] = base + VT_POUCH_WRAP, AT(wrap, WRAP_GROUP, uint64_t) = PTR(group);
    group[0] = base + VT_POUCH_GROUP;
    AT(group, GROUP_SCREEN, uint64_t) = PTR(scr), AT(group, GROUP_LIST, uint64_t) = PTR(list);
    list[0] = base + VT_SLIDE_LIST;
    AT(boxes, BM_WAIT, int32_t) = -1;
    AT(list, LST_VIEW_H, float) = SHOWN * ROW_H;
    AT(list, LST_ROW_H, float) = ROW_H, AT(list, LST_LAST, int32_t) = ITEM_ROWS - 1;
    AT(list, LST_VISIBLE, int32_t) = SHOWN, AT(list, LST_JUMP, int32_t) = -1;
    AT(list, LST_FLAGS, uint8_t) = LST_VERTICAL, AT(list, LST_ENABLED, uint8_t) = 1;
    AT(list, LST_PAGES, int32_t) = PAGES, AT(list, LST_PAGES + 8, uint64_t) = PTR(pages);
    uint64_t *prev = &AT(scr, SCR_NODES + 8, uint64_t);
    AT(scr, SCR_NODES + 0x14, int32_t) = 8;
    for (int i = 0; i < PAGES; i++) {
        pages[i] = PTR(page[i]), page[i][0] = vt, AT(page[i], PAGE_PANE, uint64_t) = PTR(row_pane[i]);
        AT(page[i], PAGE_BUTTONS, int32_t) = COLS, AT(page[i], PAGE_BUTTONS + 8, uint64_t) = PTR(page_btn[i]);
        for (int c = 0; c < COLS; c++) {
            uint64_t *nd = node[i][c], *b = btn[i][c], *pn = pane[i][c];
            page_btn[i][c] = PTR(b), b[0] = nd[0] = vt;
            *prev = PTR(&nd[1]), prev = &nd[2];
            AT(nd, NODE_BUTTON, uint64_t) = PTR(b), AT(nd, NODE_SCREEN, uint64_t) = PTR(scr);
            AT(b, BTN_FLAGS, uint32_t) = BTN_USABLE, AT(b, BTN_HIT_PANE, uint64_t) = PTR(pn);
            AT(b, BTN_LAYOUT, uint64_t) = PTR(blyt[i][c]), AT(blyt[i][c], LYT_ROOT, uint64_t) = PTR(pn);
            AT(pn, PANE_FLAG, uint8_t) = 1, AT(pn, PANE_ALPHA, uint8_t) = 255;
            AT(pn, PANE_SIZE, float) = 180, AT(pn, PANE_SIZE + 4, float) = 90;
            AT(pn, PANE_MTX, float) = 1, AT(pn, PANE_MTX + 0x14, float) = 1;
        }
    }
    *prev = PTR(&AT(scr, SCR_NODES, uint64_t));
    ctl[CTL_ACTIVE / 8] = PTR(node[0][0]);
    layout();
}

int main(void) {
    build();
    mouse_x = mouse_y = 0.02f;
    poll(), frame(), poll();
    assert(menu_cursor_pointer() && menu_cursor_list());
    // 已在顶端：向上滚不写入
    wheel(1);
    assert(!row() && !AT(list, LST_STATE, uint8_t) && ctl[CTL_ACTIVE / 8] == PTR(node[0][0]));
run:
    // 向下滚一行：画面分多帧移动，指针仍归菜单，焦点一直在指针下的物品上，没有脱离过
    point_at(1, 1);
    settle();
    assert(ctl[CTL_ACTIVE / 8] == item(1, 1));
    bare_frames = 0, wheel(-1);
    assert(row() == 1 && !(AT(list, LST_STATE, uint8_t) & LST_DETACH));
    frame(), poll();
    assert(AT(list, LST_POS, float) > 0 && AT(list, LST_POS, float) < ROW_H);
    assert(menu_cursor_pointer() && menu_cursor_list());
    follow(1);
    assert(ctl[CTL_ACTIVE / 8] == item(2, 1));
    // 滚动途中继续滚：在目标行上累加，到底停住；行对象换行时焦点不跟着跳
    wheel(-1), frame(), wheel(-2), frame();
    assert(row() == 4 && moving());
    wheel(-20);
    assert(row() == ITEM_ROWS - SHOWN);
    follow(1);
    assert(AT(list, LST_POS, float) == 9 * ROW_H && ctl[CTL_ACTIVE / 8] == item(10, 1));
    assert(rate > 0.15f || !bare_frames);
    // 指针在最上和最下的整行上，来回滚
    for (int r = 0; r < SHOWN; r += SHOWN - 1) {
        point_at(r, 0), settle();
        wheel(4), follow(r), wheel(-1), frame(), frame(), wheel(3), follow(r);
        assert(row() == 3 && ctl[CTL_ACTIVE / 8] == item(3 + r, 0));
        wheel(-6), follow(r);
        assert(row() == 9 && ctl[CTL_ACTIVE / 8] == item(9 + r, 0));
    }
    // 滚动途中移动指针：下一帧就换到新指着的物品
    point_at(1, 0), settle(), wheel(9), frame(), poll(), frame();
    point_at(2, 1), follow(2);
    assert(!row() && ctl[CTL_ACTIVE / 8] == item(2, 1));
    // 途中有一次读错位置：不换到读错的物品上
    point_at(1, 0), settle(), wheel(-1), frame(), poll(), frame();
    view(400), odd_reads = 8, poll(), frame();
    assert(moving() && !odd_reads && ctl[CTL_ACTIVE / 8] == item(focus_row(), 0));
    // 请求焦点后、游戏处理前，那一行恰好变成半露：列表不因此多滚一行
    for (int i = 0; i < PAGES; i++)
        if (!AT(page[i], PAGE_SHOWN, uint8_t) && page_row[i] != focus_row())
            mouse_y = 0.5f - AT(pane[i][0], PANE_MTX + 0x1c, float) / 1080;
    poll();
    assert(AT(scr, SCR_REQUEST, uint8_t) & 4);
    for (int i = 0; i < PAGES; i++) AT(page[i], PAGE_SHOWN, uint8_t) = 2;
    frame();
    assert(row() == 1 && !extra_rows);
    point_at(1, 0), wheel(9), follow(1);
    // 另一个线程同时读手柄：不插手正在处理的滚动，这时转动的一格留给下一次
    point_at(1, 0), settle(), wheel(-1), nested = 1, poll();
    assert(!nested && row() == 1 && g_scroll == -1);
    poll(), follow(1);
    assert(row() == 2 && !g_scroll);
    wheel(9), follow(1);
    // 途中移出物品：焦点随原来的行移动，行不再完整显示后脱离；移回来又接上
    point_at(1, 0), settle(), wheel(-9), frame();
    mouse_x = mouse_y = 0.02f;
    for (int i = 0; i < 6; i++) poll(), frame();
    assert(moving() && !ctl[CTL_ACTIVE / 8] && AT(boxes, BM_WAIT, int32_t) == 0);
    point_at(1, 0), follow(1);
    assert(row() == 9 && ctl[CTL_ACTIVE / 8] == item(10, 0));
    // 指针不在物品上：不请求焦点，留给游戏选，画面也不回去
    mouse_x = mouse_y = 0.02f;
    settle(), wheel(1);
    assert(row() == 8 && (AT(list, LST_STATE, uint8_t) & LST_DETACH) == LST_DETACH);
    frame();
    assert(!ctl[CTL_ACTIVE / 8] && !AT(scr, SCR_REQUEST, uint8_t));
    settle();
    assert(row() == 8 && !AT(page[(focus_row()) % PAGES], PAGE_SHOWN, uint8_t));
    // 指针在半露的行上：不选它
    point_at(3, 0);
    wheel(8), settle();
    assert(!row() && AT(page[3], PAGE_SHOWN, uint8_t) == 2 && focus_row() >= 0 && focus_row() < SHOWN);
    assert(!extra_rows);
    if (rate < 0.15f) { rate = 0.2f; goto run; }
    // 手柄是最后使用的设备：不生效，留下的格数丢弃
    kbm = 0, wheel(-1);
    assert(!menu_cursor_list() && !row());
    kbm = 1, poll();
    assert(menu_cursor_list() && !row());
    // 其他菜单不接收滚轮
    strcpy(name, "Shop_00"), wheel(-1);
    assert(!menu_cursor_list() && !row());
    strcpy(name, "Pouch_00"), poll();
    // 列表停用、等待跳转、背包自己不许整页滚动时都不写入
    AT(list, LST_ENABLED, uint8_t) = 0, wheel(-1), assert(!row()), AT(list, LST_ENABLED, uint8_t) = 1;
    AT(list, LST_JUMP, int32_t) = 0, wheel(-1), assert(!row()), AT(list, LST_JUMP, int32_t) = -1;
    AT(pouch_mgr, 0x1dba0, uint8_t) = 1, wheel(-1), assert(!row()), AT(pouch_mgr, 0x1dba0, uint8_t) = 0;
    assert(!logs);
    // 结构对不上：不写入，只记一条日志
    list[0] += 8, wheel(-1), wheel(-1);
    assert(!row() && !AT(list, LST_STATE, uint8_t) && !menu_cursor_list() && logs == 1);
    puts("menu scroll: smooth rows, clamping, focus following the pointer and every guard passed");
    return 0;
}
'''


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--cc', required=True)
    args = ap.parse_args()
    with tempfile.TemporaryDirectory(prefix='totk-scroll-') as tmp:
        folder = Path(tmp)
        (folder / 'layout.h').write_text('#define MOD_MAIN_BASE ((uint64_t)(uintptr_t)fake_main)\n', encoding='utf-8')
        source = folder / 'check.c'
        source.write_text(HARNESS, encoding='utf-8')
        exe = folder / ('check.exe' if os.name == 'nt' else 'check')
        link = [] if os.name == 'nt' else ['-lm']
        subprocess.run([args.cc, '-O1', '-Wall', '-fno-strict-aliasing', '-I', str(folder), '-I', str(ROOT / 'runtime'),
                        str(source), *link, '-o', str(exe)], check=True)
        subprocess.run([str(exe)], check=True)


if __name__ == '__main__':
    main()
