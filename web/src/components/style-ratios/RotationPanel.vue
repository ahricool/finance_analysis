<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { ChevronLeft, ChevronRight, Play, Pause } from 'lucide-vue-next';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import BilingualLabel from '@/components/app/BilingualLabel.vue';
import { Skeleton } from '@/components/ui/skeleton';
import { Input } from '@/components/ui/input';
import { Button } from '@/components/ui/button';
import { useStyleRotation } from '@/composables/useStyleRotation';
import { identity, num, pct, tone, type Market } from '@/types/styleRatios';
import { componentsAt, issue, migration, scoreText, signed, weight, zoneName } from '@/utils/styleRotation';
import RelativeRotationChart from './RelativeRotationChart.vue';
import RiskAppetitePanel from './RiskAppetitePanel.vue';
import RotationTables from './RotationTables.vue';
import RotationHelp from './RotationHelp.vue';

const props = defineProps<{ market: Market; date: string; revision: number }>();
defineEmits<{ refresh: [] }>();
const {
  data,
  error,
  period,
  tail,
  focus,
  active,
  breakdown,
  index,
  day,
  playing,
  resetDay,
  lock,
  toggle,
  latest,
  replace,
  inspect,
  openPair,
} = useStyleRotation(props);
const search = ref(''),
  filter = ref('全部'),
  chosen = ref<string[]>([]),
  hidden = ref<string[]>([]);
const dismissed = ref(false);
watch(error, () => {
  dismissed.value = false;
});
const chart = ref<HTMLElement>(),
  tables = ref<HTMLElement>();
const risk = computed(() => data.value?.risk);
const rows = computed(() => (data.value ? componentsAt(data.value, index.value) : []));
const moves = computed(() => data.value?.assets.filter((a) => migration(a, index.value)) || []);
const incoming = computed(() => moves.value.filter((a) => a.zone[index.value] === 'leading'));
const outgoing = computed(() => moves.value.filter((a) => a.previous[index.value] === 'leading'));
const matches = computed(
  () =>
    data.value?.assets.filter(
      (a) =>
        (filter.value === '全部' ||
          (filter.value === '已选' ? chosen.value.includes(a.leg.code) : a.category === 'equity')) &&
        (identity(a.leg) + a.leg.styleName).toLowerCase().includes(search.value.trim().toLowerCase()),
    ) || [],
);
const visible = computed(() => matches.value.filter((a) => !hidden.value.includes(a.leg.code)));
const related = computed(() =>
  data.value?.pairs.filter((p) => focus.value && p.signals.includes(focus.value.leg.code)),
);
const score = computed(() => risk.value?.score[index.value] ?? null);
const delta = computed(() => risk.value?.delta5[index.value] ?? null);
const base = computed(() => risk.value?.benchmark20[index.value] ?? null);
const bands = ['强防御', '偏防御', '中性', '偏进攻', '强进攻'];
watch(
  focus,
  (a) => {
    if (a && !chosen.value.includes(a.leg.code)) chosen.value.push(a.leg.code);
  },
  { immediate: true },
);
function select(code: string, scroll = false) {
  hidden.value = hidden.value.filter((c) => c !== code);
  if (!matches.value.some((a) => a.leg.code === code)) {
    filter.value = '全部';
    search.value = '';
  }
  void inspect({ focus: code, component: undefined });
  if (scroll) chart.value?.scrollIntoView({ block: 'start' });
}
function reset() {
  search.value = '';
  chosen.value = [];
  hidden.value = [];
  filter.value = '全部';
  void replace({ focus: undefined, component: undefined });
}
function pick(key: string) {
  void inspect({ panel: 'score', component: key });
  tables.value?.scrollIntoView({ block: 'start' });
}
</script>
<template>
  <AppApiErrorAlert
    v-if="error && !dismissed"
    :error="error"
    action-label="重试"
    @action="$emit('refresh')"
    @dismiss="dismissed = true"
  />
  <Skeleton
    v-else-if="!data && !error"
    class="h-96 w-full"
  />
  <div
    v-else-if="data && risk && day"
    class="min-w-0 space-y-3 text-sm"
    data-testid="rotation-panel"
  >
    <section class="rounded-xl border bg-card p-4">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex flex-wrap items-baseline gap-2">
          <strong data-testid="rotation-day">{{ market }} · 回看 {{ day }}</strong>
          <span class="text-xs text-muted-foreground">数据截止 {{ data.meta.target }}</span>
        </div>
        <div class="flex flex-wrap items-center gap-1">
          <Button
            size="sm"
            variant="outline"
            aria-label="上一交易日"
            :disabled="index <= data.meta.offset"
            @click="lock(index - 1)"
          >
            <ChevronLeft />
          </Button>
          <Button
            size="sm"
            variant="outline"
            :disabled="data.sessions.length - data.meta.offset <= 1"
            @click="toggle"
          >
            <Pause v-if="playing" /><Play v-else />{{ playing ? '暂停' : '播放' }}
          </Button>
          <Button
            size="sm"
            variant="outline"
            aria-label="下一交易日"
            :disabled="index >= data.sessions.length - 1"
            @click="lock(index + 1)"
          >
            <ChevronRight />
          </Button>
          <Button
            size="sm"
            variant="ghost"
            @click="latest"
          >
            回到最新
          </Button>
        </div>
      </div>
      <p
        v-if="resetDay"
        role="status"
        class="mt-2 text-xs text-muted-foreground"
      >
        回放日不在当前窗口，已定位到截止日。
      </p>
      <div class="mt-4 grid items-center gap-4 lg:grid-cols-[minmax(260px,1fr)_2fr]">
        <div>
          <div class="flex items-center gap-2">
            <strong class="text-3xl tabular-nums">{{ scoreText(score) }}</strong>
            <BilingualLabel
              v-if="risk.state[index]"
              :enum-value="'fa_' + risk.state[index]"
              class="font-semibold"
            />
            <span v-else>暂无综合分</span>
            <span class="ml-auto text-xs text-muted-foreground">综合风险偏好 · 0–100</span>
          </div>
          <div class="relative mt-2 grid grid-cols-5 gap-0.5">
            <span
              v-for="(band, i) in bands"
              :key="band"
              class="border-t-4 pt-1 text-center text-[11px] text-muted-foreground"
              :class="
                ['border-sky-600', 'border-sky-400', 'border-slate-400', 'border-orange-400', 'border-rose-500'][i]
              "
            >{{ band }}</span>
            <i
              v-if="score != null"
              class="absolute -top-1 h-3 w-1 -translate-x-1/2 rounded-full bg-foreground ring-1 ring-card"
              :style="{ left: score + '%' }"
            />
          </div>
        </div>
        <div class="grid grid-cols-3 gap-3 text-xs sm:grid-cols-5">
          <div
            v-for="n in [1, 5, 20] as const"
            :key="n"
          >
            <span class="text-muted-foreground">{{ n }} 日分差</span>
            <p
              class="mt-1 text-base font-semibold tabular-nums"
              :class="tone(risk[`delta${n}`][index])"
            >
              {{ signed(risk[`delta${n}`][index]) }} 分
            </p>
            <span
              v-if="risk[`changed${n}`][index]"
              class="text-muted-foreground"
            >覆盖发生变化</span>
          </div>
          <div>
            <span class="text-muted-foreground">有效权重 · 组合</span>
            <p class="mt-1 font-semibold">
              {{ weight(risk.coverage[index]) }} · {{ risk.count[index] }}/{{ rows.length }}
            </p>
          </div>
          <div>
            <BilingualLabel
              label="rrgBase"
              compact
              class="text-muted-foreground"
            />
            <p
              class="mt-1 text-base font-semibold"
              :class="tone(base)"
            >
              {{ pct(base) }}
            </p>
          </div>
        </div>
      </div>
      <div
        class="mt-3 text-xs leading-5 text-muted-foreground"
        role="status"
      >
        <p v-if="score == null">
          {{ risk.reason[index] === 'coverage' ? '覆盖不足 70%' : '有效组合不足 4 组' }} · 缺失权重
          {{ weight(1 - risk.coverage[index])
          }}<span v-if="day === data.meta.target"> · 最近有效评分 {{ data.meta.lastValid || '暂无' }}</span>
        </p>
        <p v-else-if="risk.coverage[index] < 1">
          覆盖 {{ weight(risk.coverage[index]) }} · 部分成分缺失
        </p>
        <span v-if="delta != null">近 5 日{{ delta === 0 ? '持平' : (delta > 0 ? '升温 ' : '降温 ') + num(Math.abs(delta), 1) + ' 分' }}。</span>
        <span v-if="score != null && score >= 60 && base != null && base < 0">基准近 20 日下跌，进攻组可能只是跌得较少。</span>
        <span v-if="risk.coverage[index] < 1 || data.assets.some((a) => !a.zone[index])">缺口见下方明细，可由管理员在「初始化 / 补数」更新整个市场。</span>
      </div>
    </section>
    <div class="grid min-w-0 items-start gap-3 lg:grid-cols-[minmax(0,1.85fr)_minmax(320px,1fr)]">
      <section
        ref="chart"
        class="min-w-0 scroll-mt-20 rounded-xl border bg-card p-3 sm:p-4"
      >
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex items-baseline gap-2">
            <BilingualLabel
              label="rrg"
              class="font-semibold"
            /><span class="text-xs text-muted-foreground">FA 自定义算法</span>
          </div>
          <div class="flex items-center gap-1 text-xs">
            尾迹
            <button
              v-for="n in [5, 10, 20]"
              :key="n"
              :aria-pressed="tail === n"
              class="rounded-md px-2 py-1 aria-pressed:bg-brand/10 aria-pressed:text-brand"
              @click="replace({ tail: String(n) })"
            >
              {{ n }} 日
            </button>
          </div>
        </div>
        <p class="mt-1 text-xs text-muted-foreground">
          统一基准下的单只 ETF · {{ identity(data.meta.benchmark) }} · ▲ 临界
        </p>
        <div
          v-for="(list, i) in [incoming, outgoing]"
          :key="i"
          class="mt-2 flex flex-wrap gap-2 text-xs"
        >
          <strong>{{ i ? '离开领先' : '进入领先' }}</strong>
          <span
            v-if="!list.length"
            class="text-muted-foreground"
          >{{ i ? '无离开' : '无新增' }}</span>
          <button
            v-for="a in list"
            :key="a.leg.code"
            class="text-left text-brand"
            @click="select(a.leg.code)"
          >
            {{ identity(a.leg) }} · {{ migration(a, index) }}
          </button>
        </div>
        <RelativeRotationChart
          class="mt-3"
          :data="data"
          :assets="visible"
          :index="index"
          :focus="visible.find((a) => a === focus)"
          :tail="tail"
          :playing="playing"
          @select="select"
        />
        <div
          v-if="focus"
          class="my-2 space-y-1 rounded-md bg-muted/60 p-2 text-xs leading-5"
        >
          <strong>{{ identity(focus.leg) }} · {{ migration(focus, index) || zoneName(focus.zone[index]) }}</strong>
          <p v-if="focus.zone[index]">
            X {{ num(focus.x[index]) }} · Y {{ num(focus.y[index]) }} · 自身 20 日 {{ pct(focus.own[index]) }} · 超额
            {{ pct(focus.excess[index], ' 个百分点') }}
          </p>
          <p v-else>
            {{ issue(focus, index) }}
          </p>
          <button
            v-for="p in related"
            :key="p.pairKey"
            class="mr-3 text-left text-brand"
            @click="openPair(p.pairKey)"
          >
            {{ p.name }} · {{ p.signals[0] === focus.leg.code ? '分子' : '分母' }} ·
            {{ rows.some((c) => c.pairKey === p.pairKey) ? '入分' : '未入分' }} ↗
          </button>
        </div>
        <div class="my-3 flex flex-wrap items-center gap-1 text-xs">
          <button
            v-for="f in ['全部', '仅股票 ETF', '已选']"
            :key="f"
            :aria-pressed="filter === f"
            class="rounded-md px-2 py-1 aria-pressed:bg-brand/10 aria-pressed:text-brand"
            @click="filter = f"
          >
            {{ f }}
          </button>
          <Input
            v-model="search"
            class="h-7 w-36 text-xs"
            placeholder="搜索代码或名称"
            aria-label="搜索代码或名称"
          />
          <button
            class="ml-auto text-brand"
            @click="reset"
          >
            重置
          </button>
        </div>
        <div class="grid gap-x-3 gap-y-1 text-xs sm:grid-cols-2">
          <div
            v-for="a in matches"
            :key="a.leg.code"
            class="flex items-center gap-1.5 rounded-md py-1"
            :class="{ 'bg-brand/10 text-brand': a === focus }"
          >
            <input
              v-model="chosen"
              type="checkbox"
              class="accent-brand"
              :value="a.leg.code"
              :aria-label="'选择 ' + identity(a.leg)"
            />
            <button
              class="flex flex-1 items-center gap-1 text-left"
              :aria-pressed="focus === a"
              @click="select(a.leg.code)"
            >
              <b class="min-w-5 text-center">{{ data.assets.indexOf(a) + 1 }}</b>
              <span>{{ identity(a.leg) }}
                <BilingualLabel
                  v-if="a.category !== 'equity'"
                  :enum-value="'rrg_' + a.category"
                  compact
                /></span>
              <span class="ml-auto shrink-0 text-muted-foreground">{{
                a.zone[index] ? zoneName(a.zone[index]) : '缺数'
              }}</span>
            </button>
            <button
              class="shrink-0 text-muted-foreground"
              :aria-label="(hidden.includes(a.leg.code) ? '显示 ' : '隐藏 ') + identity(a.leg)"
              @click="
                hidden = hidden.includes(a.leg.code) ? hidden.filter((c) => c !== a.leg.code) : [...hidden, a.leg.code]
              "
            >
              {{ hidden.includes(a.leg.code) ? '显示' : '隐藏' }}
            </button>
          </div>
        </div>
        <p class="mt-2 text-xs text-muted-foreground">
          勾选后切至「已选」。筛选仅影响图表和象限明细，领先迁移与评分覆盖全市场预设。
        </p>
      </section>
      <RiskAppetitePanel
        :data="data"
        :rows="rows"
        :index="index"
        :active="active"
        @pick="pick"
        @lock="lock"
        @period="period !== $event && inspect({ window: $event })"
      />
    </div>
    <div
      ref="tables"
      class="scroll-mt-20"
    >
      <RotationTables
        :data="data"
        :assets="visible"
        :index="index"
        :rows="rows"
        :focus="focus"
        :active="active"
        :breakdown="breakdown"
        @tab="replace({ panel: $event ? 'score' : undefined, component: undefined })"
        @open="openPair($event, true)"
        @select="select($event, true)"
      />
    </div>
    <RotationHelp
      :data="data"
      :day="day"
    />
  </div>
</template>
