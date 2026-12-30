<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, ref, watch } from 'vue';
import { Bell, Star, RefreshCw, Plus } from 'lucide-vue-next';
import { useStyleRatios } from '@/composables/useStyleRatios';
import { useAuth } from '@/composables/useAuth';
import { tasksApi } from '@/api/tasks';
import { ratios } from '@/api/styleRatios';
import { ratioLabels } from '@/utils/styleRatioLabels';
import { labels, num, pct, tone, type ChartFocus, options, type Card, type Edit } from '@/types/styleRatios';
import { formatDateTime } from '@/utils/format';
import PageHeader from '@/components/layout/PageHeader.vue';
import AppConfirmDialog from '@/components/app/AppConfirmDialog.vue';
import AppDatePicker from '@/components/app/AppDatePicker.vue';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import FieldSelect from '@/components/forms/FieldSelect.vue';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import StockLink from '@/components/stocks/StockLink.vue';
import RatioOverview from '@/components/style-ratios/RatioOverview.vue';
import RatioChart from '@/components/style-ratios/RatioChart.vue';
import PairEditor from '@/components/style-ratios/PairEditor.vue';
import ValidationPanel from '@/components/style-ratios/ValidationPanel.vue';
const RotationPanel = defineAsyncComponent(() => import('@/components/style-ratios/RotationPanel.vue'));
const {
  market,
  rotation,
  revision,
  cards,
  selected,
  detail,
  performance,
  error,
  refresh,
  loading,
  compare,
  fail,
  range,
  date,
  start,
  rule,
  set,
  choose,
} = useStyleRatios();
const { currentUser } = useAuth();
const admin = computed(() => currentUser.value?.role === 'admin');
const busy = ref(false),
  editor = ref<'new' | 'copy'>(),
  deleting = ref(false),
  maintenance = ref(false);
const mode = ref('ratio'),
  tab = ref('信号记录'),
  focus = ref<ChartFocus>(),
  top = ref<HTMLElement>();
const from = ref(''),
  to = ref(''),
  task = ref('');
const progress = ref('');
watch(task, (id, _, cleanup) => {
  progress.value = '';
  if (!id) return;
  let cancelled = false;
  let timer: ReturnType<typeof setTimeout>;
  let misses = 0;
  async function poll() {
    try {
      const info = await tasksApi.getTaskRunDetail(id);
      if (cancelled) return;
      progress.value = [info.message, info.progress == null ? '' : info.progress + '%'].filter(Boolean).join(' · ');
      if (['completed', 'partial', 'skipped', 'failed', 'cancelled'].includes(info.status)) {
        refresh();
        return;
      }
      if (!info.status) return;
      misses = 0;
    } catch {
      // A queued task may not yet have a TaskRecord.
      if (cancelled || ++misses >= 10) return;
    }
    timer = setTimeout(poll, 4000);
  }
  timer = setTimeout(poll, 2500);
  cleanup(() => {
    cancelled = true;
    clearTimeout(timer);
  });
});
const p = computed(() => detail.value?.current);
const subscribed = computed(() => selected.value?.subscribed && selected.value.rule === rule.value);
const previous = computed(() =>
  detail.value?.events
    .slice()
    .reverse()
    .find((e) => e.action === p.value?.direction && e.day !== p.value?.day),
);
const names = computed(() => ratioLabels(detail.value?.legs || [], rule.value));
watch([mode, tab], () => {
  compare.value = mode.value === 'nav' || ['策略对比', '参数敏感性'].includes(tab.value);
});
watch(rotation, () => {
  deleting.value = false;
  editor.value = undefined;
});
watch(market, () => {
  editor.value = undefined;
  maintenance.value = false;
  task.value = '';
  deleting.value = false;
  from.value = to.value = '';
});
watch([() => selected.value?.key, rule, date], () => {
  focus.value = undefined;
  editor.value = undefined;
});
async function act(fn: () => Promise<void>) {
  if (busy.value) return;
  const originalMarket = market.value;
  busy.value = true;
  error.value = undefined;
  try {
    await fn();
  } catch (e) {
    if (originalMarket === market.value) fail(e);
  } finally {
    busy.value = false;
  }
}
function prefer(c: Card, body: { favorite?: boolean; rule?: string; subscribed?: boolean }) {
  const m = market.value;
  void act(async () => {
    await ratios.prefer(c.key, body);
    if (m === market.value) refresh();
  });
}
function save(body: Edit, key?: string) {
  void act(async () => {
    const accepted = await ratios.save(body, key);
    if (body.market !== market.value) return;
    editor.value = undefined;
    task.value = accepted.taskId;
    cards.value = [];
    await set({ pair: accepted.key, rule: undefined, start: undefined });
    refresh();
  });
}
function remove() {
  const c = selected.value;
  if (!c?.private) return;
  void act(async () => {
    await ratios.remove(c.key);
    if (market.value === c.config.market) {
      cards.value = [];
      task.value = '';
      await set({ pair: undefined, rule: undefined, start: undefined });
      refresh();
    }
  });
}
function run(key?: string) {
  const m = market.value;
  void act(async () => {
    const result = await ratios.run(m, key, from.value, to.value);
    if (market.value === m) task.value = result.taskId;
  });
}
function scroll() {
  top.value?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}
async function locate(day: string, end?: string) {
  mode.value = 'ratio';
  focus.value = { start: day, end };
  await nextTick();
  top.value?.querySelector('[data-ratio-chart]')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}
</script>
<template>
  <div
    ref="top"
    class="min-w-0 scroll-mt-20 space-y-4"
  >
    <PageHeader
      title="风格比值"
      en="Style ratios · ETF"
      :description="rotation ? '收盘后研究 · 相对表现与风险偏好观察' : '收盘后研究 · 所有操作仅为规则模拟'"
    >
      <template #actions>
        <Button
          variant="outline"
          size="sm"
          :disabled="loading"
          @click="refresh"
        >
          <RefreshCw class="size-4" />刷新
        </Button>
        <Button
          v-if="admin"
          variant="outline"
          size="sm"
          @click="maintenance = !maintenance"
        >
          初始化 / 补数
        </Button>
        <Button
          v-if="!rotation"
          size="sm"
          @click="editor = 'new'"
        >
          <Plus class="size-4" />新建组合
        </Button>
      </template>
    </PageHeader>
    <div class="flex flex-wrap items-center gap-2">
      <div class="inline-flex rounded-lg bg-muted p-1">
        <button
          v-for="(name, i) in ['比值研究', '市场轮动']"
          :key="name"
          class="rounded-md px-4 py-1.5 text-sm font-medium"
          :class="rotation === !!i ? 'bg-card text-brand shadow-sm' : 'text-muted-foreground'"
          :aria-pressed="rotation === !!i"
          @click="set({ view: i ? 'rotation' : undefined })"
        >
          {{ name }}
        </button>
      </div>
      <AppDatePicker
        v-if="rotation"
        class="w-52"
        placeholder="最新收盘"
        min="2016-12-27"
        :model-value="date"
        @update:model-value="set({ as_of: $event || undefined, play_day: undefined })"
      />
    </div>
    <div
      v-if="admin && maintenance"
      class="flex flex-wrap items-center gap-2 rounded-xl border bg-card p-4"
    >
      <AppDatePicker
        v-model="from"
        placeholder="开始交易日"
        min="2016-12-27"
      /><AppDatePicker
        v-model="to"
        placeholder="结束交易日"
        :min="from || '2016-12-27'"
      />
      <Button
        v-if="!rotation"
        variant="outline"
        :disabled="busy || !selected"
        @click="run(selected?.key)"
      >
        当前组合
      </Button><Button
        :disabled="busy"
        @click="run()"
      >
        整个市场
      </Button>
      <p class="w-full text-xs text-muted-foreground">
        日期留空初始化。按区间补数会统一刷新相关预设 ETF 的复权历史并重放到最新收盘。个人组合只读已有日线。
      </p>
    </div>
    <p
      v-if="task"
      class="break-all rounded-lg bg-muted p-3 text-sm"
      role="status"
    >
      任务已提交 {{ task }} · <RouterLink
        class="text-brand"
        to="/tasks/runs"
      >
        查看任务进度
      </RouterLink> ·
      {{ progress || '等待任务记录' }}
    </p>
    <PairEditor
      v-if="editor && !rotation"
      :key="editor"
      :market="market"
      :card="editor === 'copy' ? selected : undefined"
      :busy="busy"
      @cancel="editor = undefined"
      @save="save"
    />
    <AppApiErrorAlert
      v-if="error"
      :error="error"
      action-label="重试"
      @action="refresh"
      @dismiss="error = undefined"
    />
    <RotationPanel
      v-if="rotation"
      :key="market"
      :market="market"
      :date="date"
      :revision="revision"
      @refresh="refresh"
    />
    <div
      v-if="selected"
      class="flex flex-wrap items-center gap-2"
    >
      <FieldSelect
        class="w-56 max-w-full"
        aria-label="选择组合"
        :model-value="selected.key"
        :options="cards.map((c) => ({ value: c.key, label: c.config.name }))"
        @change="choose"
      />
      <FieldSelect
        class="w-36"
        aria-label="选择规则"
        :model-value="rule"
        :options="options(selected.config.rules)"
        @change="set({ rule: $event })"
      />
      <AppDatePicker
        class="w-40"
        placeholder="最新收盘"
        min="2016-12-27"
        :model-value="date"
        @update:model-value="set({ as_of: $event || undefined })"
      />
      <Button
        v-if="market === 'CN'"
        variant="ghost"
        size="sm"
        @click="choose(selected.key === 'cn_chinext_div' ? 'cn_star_chinext_div' : 'cn_chinext_div')"
      >
        {{ selected.key === 'cn_chinext_div' ? '双创 / 红利' : '创业板 / 红利' }}
      </Button>
      <Button
        variant="outline"
        size="sm"
        @click="editor = 'copy'"
      >
        {{ selected.private ? '编辑' : '复制并设线' }}
      </Button>
      <Button
        v-if="selected.private"
        size="sm"
        variant="ghost"
        @click="deleting = true"
      >
        删除
      </Button>
    </div>
    <AppConfirmDialog
      v-model:open="deleting"
      title="删除个人组合"
      description="同时移除该组合的收藏和订阅。"
      destructive
      @confirm="remove"
    />
    <Skeleton
      v-if="loading || (!detail && selected && !error)"
      class="h-96 w-full"
    />
    <template v-if="detail && selected">
      <p
        v-if="detail.issue || selected.issue"
        class="rounded-lg bg-muted p-3 text-sm"
        role="status"
      >
        {{ detail.issue || selected.issue }} · 目标 {{ detail.target }} · 最近有效 {{ detail.actual || '—' }}
      </p>
      <p
        v-if="selected.version && detail.version !== selected.version"
        role="status"
        class="text-sm text-muted-foreground"
      >
        行情已更新。主图按最新本地日线重算，总览仍是上次发布结果。
      </p>
      <div class="grid min-w-0 gap-4 xl:grid-cols-[minmax(0,1fr)_320px]">
        <RatioChart
          :key="detail.key + rule + date"
          :data="detail"
          :performance="performance"
          :mode="mode"
          :range="range"
          :focus="focus"
          @mode="mode = $event"
          @range="set({ range: $event })"
        />
        <aside class="min-w-0 space-y-3 rounded-xl border bg-card p-4 text-sm">
          <div class="flex items-center justify-between text-xs text-muted-foreground">
            <span>{{ labels[rule] }} · {{ detail.target }}</span><button
              :aria-pressed="selected.favorite"
              aria-label="收藏当前组合"
              @click="prefer(selected, { favorite: !selected.favorite })"
            >
              <Star
                class="size-4"
                :class="selected.favorite ? 'fill-brand text-brand' : ''"
              />
            </button>
          </div>
          <div
            v-if="p"
            class="flex items-center gap-3"
          >
            <strong class="text-3xl tabular-nums">{{ num(p.ratio) }}</strong><span
              class="rounded-md bg-brand/10 px-2 py-1 text-xs font-semibold text-brand"
            >{{ p.stage }}</span>
          </div>
          <div
            v-if="p"
            class="grid grid-cols-4 gap-1 text-xs"
          >
            <div
              v-for="n in ['change1', 'change5', 'change20', 'change60'] as const"
              :key="n"
            >
              <span class="text-muted-foreground">{{ n.slice(6) }} 日</span>
              <div :class="tone(p[n])">
                {{ pct(p[n]) }}
              </div>
            </div>
          </div>
          <div
            v-if="p"
            class="text-xs text-muted-foreground"
          >
            1 / 3 / 5 年位置 · {{ [p.rank1, p.rank3, p.rank5].map((v) => pct(v).replace('+', '')).join(' / ') }}
          </div>
          <div class="space-y-1.5 rounded-lg bg-muted/60 p-3 text-xs leading-relaxed">
            <p>{{ names.explain }}相等、回到区间或缺数时，确认重新计数。</p>
            <template v-if="p">
              <p>
                下轨 {{ num(p.lower) }} · 上轨 {{ num(p.upper) }}
                <span v-if="rule === 'staged'"> · 停投 {{ num(detail.config.stop) }}</span>
              </p>
              <p v-if="p.stage === '缺数'">
                {{ p.reason }}
              </p>
              <p v-else-if="p.stage === '待执行'">
                已连续 {{ p.progress }} 日{{ p.reason }}，计划
                {{ detail.events.at(-1)?.planned || '下一交易日' }} 收盘模拟{{ names.actions[p.direction || ''] }}。
              </p>
              <p v-else-if="p.progress">
                连续 {{ p.progress }} / {{ detail.config.confirm }} 日{{ p.reason }}，还需 {{ p.remaining }} 日确认{{
                  names.actions[p.direction || '']
                }}。
              </p>
              <p v-else>
                模拟{{ names.actions[p.direction || ''] }}需{{ p.reason }}。距观察线还需{{
                  (p.distance ?? 0) > 0 ? '上涨' : '下跌'
                }}
                {{ pct(p.distancePct) }}（差 {{ num(p.distance) }}），严格越线 {{ detail.config.confirm }} 日确认。
              </p>
              <p>模拟 · {{ names.weights(p.weights) }}</p>
              <p v-if="detail.events.length">
                最近信号 {{ detail.events.at(-1)?.day }} · {{ names.actions[detail.events.at(-1)?.action || ''] }}
              </p>
              <button
                v-if="previous"
                class="text-brand"
                @click="locate(previous.day)"
              >
                定位同向信号 {{ previous.day }} ↗
              </button>
              <div
                v-if="previous?.outcomes.length"
                class="grid grid-cols-2 gap-1 tabular-nums"
              >
                <span
                  v-for="o in previous.outcomes"
                  :key="o.horizon"
                  :class="tone(o.excess)"
                >
                  {{ o.horizon }}日 {{ o.excess == null ? o.status : pct(o.excess, ' pp')
                  }}{{ o.status === '均亏损' ? ' 均亏' : '' }}
                </span>
              </div>
            </template>
          </div>
          <div
            v-for="(l, i) in detail.legs"
            :key="l.code"
            class="flex items-center gap-2 text-xs"
          >
            <span class="font-semibold text-muted-foreground">{{ i ? '分母' : '分子' }}</span><StockLink
              :code="l.code"
              :name="l.name"
            />
          </div>
          <Button
            size="sm"
            class="w-full"
            variant="outline"
            :disabled="busy"
            @click="prefer(selected, { rule, subscribed: !subscribed })"
          >
            <Bell class="size-4" />{{
              subscribed ? '取消站内提醒' : selected.subscribed ? '将站内提醒改为当前规则' : '订阅当前规则站内提醒'
            }}
          </Button>
          <p
            v-if="selected.subscribed && !subscribed"
            class="text-xs text-muted-foreground"
          >
            仍在订阅{{ labels[selected.rule] }}
          </p>
        </aside>
      </div>
      <details class="rounded-lg border bg-card px-4 py-3 text-xs leading-6 text-muted-foreground">
        <summary class="cursor-pointer text-foreground">
          口径与数据来源 · 共同首日 {{ detail.points[0]?.day || '—' }} = 1 · 按当前复权口径回看
        </summary>
        <p>{{ detail.config.description }} 相对走强也可能两边都亏损，不能据此判断资金流入或估值。</p>
        <p>
          分子 ETF 前复权收盘价除以分母收盘价，再除以共同首日的价格比。动态线使用当日前完整交易日，位置用前 252 / 756 /
          1260 日不高于当前值的比例。距离为观察线 ÷ 当前比值 − 1。缺口不填充。
        </p>
        <p>
          原始价格比 {{ num(p?.raw, 8) }} · 归一化 {{ num(p?.ratio, 8) }} · 下轨 {{ num(p?.lower, 8) }} · 上轨
          {{ num(p?.upper, 8) }}
        </p>
        <p
          v-for="l in detail.legs"
          :key="l.code"
        >
          {{ l.code }} - {{ l.name }} · {{ l.source || '暂无来源' }} · {{ l.first || '—' }} 至 {{ l.last || '—' }} · 缺
          {{ l.gaps }} 日
        </p>
        <p v-if="detail.config.signals.join() === '159915.SZ,515080.SH'">
          采用场内 ETF，与原研究 001593、161907 场外联接基金的起始时间、跟踪误差与费率不同。
        </p>
        <p>
          数据版本 {{ detail.version }} · {{ detail.updated ? formatDateTime(detail.updated) : '本地回看' }} ·
          预设仅供探索，固定线请按 ETF 归一化口径另设。
        </p>
      </details>
      <ValidationPanel
        :data="detail"
        :performance="performance"
        :tab="tab"
        :start="start"
        :range="range"
        @tab="tab = $event"
        @start="set({ start: $event || undefined })"
        @focus="locate"
        @error="fail"
      />
    </template>
    <RatioOverview
      v-if="cards.length"
      :key="market"
      :cards="cards"
      :selected="selected?.key || ''"
      @choose="
        choose($event);
        scroll();
      "
      @favorite="prefer($event, { favorite: !$event.favorite })"
    />
  </div>
</template>
