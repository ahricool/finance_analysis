<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue';
import { RouterLink, useRoute } from 'vue-router';
import { RefreshCw } from 'lucide-vue-next';
import { performanceApi, type Report, type Strategy } from '@/api/performance';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import { useAuth } from '@/composables/useAuth';
import { displayTimezoneLabel, formatDateTime, getDisplayTimezone, getRecentStartDate, getTodayInDisplayTimezone, localDateTimeToUtcIso } from '@/utils/format';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import AppDatePicker from '@/components/app/AppDatePicker.vue';
import FieldInput from '@/components/forms/FieldInput.vue';
import FieldSelect from '@/components/forms/FieldSelect.vue';
import PageHeader from '@/components/layout/PageHeader.vue';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import PerformanceTable from '@/components/performance/PerformanceTable.vue';
import Attribution from '@/components/performance/Attribution.vue';
import { contributionBasis, duration, environments, label, num, pct, researchMetrics, version } from '@/components/performance/display';

const Curves = defineAsyncComponent(() => import('@/components/performance/Curves.vue'));
const route = useRoute();
const { currentUser } = useAuth();
const catalog = shallowRef<Strategy[]>([]);
const strategy = ref('');
const env = ref('all');
const symbol = ref('');
const from = ref(getRecentStartDate(89));
const to = ref(getTodayInDisplayTimezone());
const loading = ref(true);
const error = shallowRef<ParsedApiError>();
const data = shallowRef<Report>();
const index = ref(0);
const markets: Record<string,string> = { contract: '合约', CN: 'A 股', US: '美股', options: '期权' };
const choices = computed(() => catalog.value.map(s => ({ value: s.market + '/' + s.key, label: markets[s.market] + ' · ' + s.name + ' · ' + s.key })));
const active = computed(() => catalog.value.find(s => s.market + '/' + s.key === strategy.value));
const account = computed(() => currentUser.value?.role === 'admin');
const venueOptions = computed(() => Object.entries(environments)
  .filter(([v]) => active.value?.market === 'contract' ? account.value || !['paper','live'].includes(v) : v === 'simulation' || (active.value?.market !== 'options' && v === 'backtest'))
  .map(([value,text]) => ({ value, label: text })));
const selected = computed(() => data.value?.reports[index.value]);
const invalid = computed(() => !from.value || !to.value || from.value > to.value);
const compared = computed(() => data.value?.reports.map((r,i) => ({...r, i, label: (i+1) + ' · ' + label(r), version: version(r) })) ?? []);
const comparison = computed(() => data.value?.environments.flatMap(e => {
  const items = compared.value.filter(s => s.environment === e);
  return items.length ? items : [{ label: environments[e] + ' · 暂无数据', i: -1 }];
}) ?? []);
const columns = { label: '环境 · 开仓模式', rate: '收益率', pnl: '累计收益', max_drawdown: '最大回撤', win_rate: '胜率', count: '笔数', duration: '平均持仓', fee: '手续费', funding: '资金费', slippage: '滑点', cost_drag: '成本拖累', cagr: '年化', sharpe: 'Sharpe', calmar: 'Calmar', base: '参考本金', start: '区间开始', end: '截止（不含）', version: '版本' };
const cards = computed(() => {
  const s = selected.value;
  if (!s) return [];
  return [
    ['累计收益',num(s.pnl), data.value?.currency], ['收益率',pct(s.rate),'年化 ' + pct(s.cagr)],
    ['最大回撤',pct(s.max_drawdown),'Calmar ' + num(s.calmar)], ['Sharpe',num(s.sharpe),'日收益 · 365 天'],
    ['胜率',pct(s.win_rate),s.count + ' 笔平仓'], ['盈亏比',num(s.payoff),'Profit Factor ' + num(s.profit_factor)],
    ['单笔期望',num(s.expectancy,4),'最大连亏 ' + s.loss_streak + ' 笔'], ['平均持仓',duration(s.duration),'按自然时长'],
    ['平均最大浮盈 MFE',pct(s.mfe),s.mfe_count + ' 笔观测'], ['平均最大浮亏 MAE',pct(s.mae),s.mae_count + ' 笔观测'],
    ['利润捕获率',pct(s.capture),s.capture_count + ' 笔有浮盈'], ['成本拖累',pct(s.cost_drag),s.base ? `逐笔成本按${contributionBasis(s)}折算后相加` : '无参考本金，未计算'],
  ];
});
let request: AbortController | undefined;
let timer: ReturnType<typeof setTimeout>;
let disposed = false;
function clear() {
  clearTimeout(timer);
  request?.abort();
  data.value = undefined;
  index.value = 0;
  error.value = undefined;
}
async function load() {
  clear();
  if (invalid.value) { loading.value = false; return; }
  const controller = new AbortController();
  request = controller;
  loading.value = true;
  try {
    if (!catalog.value.length) {
      const list = await performanceApi.catalog();
      if (disposed || controller.signal.aborted) return;
      catalog.value = list;
      selectRoute();
      return;
    }
    if (!active.value) return;
    const next = new Date(Date.parse(to.value + 'T00:00:00Z') + 86400000).toISOString().slice(0,10);
    const result = await performanceApi.report({ market: active.value.market, key: active.value.key,
      environment: env.value, symbol: symbol.value.trim().toUpperCase(),
      start: localDateTimeToUtcIso(from.value + 'T00:00'), end: localDateTimeToUtcIso(next + 'T00:00') }, controller.signal);
    if (!controller.signal.aborted) data.value = result;
  } catch (e) {
    if (!controller.signal.aborted) error.value = getParsedApiError(e);
  } finally {
    if (!controller.signal.aborted) loading.value = false;
  }
}
function mainRange() {
  const range = active.value?.backtest_range;
  if (!range) return;
  env.value = 'backtest';
  from.value = range.start;
  to.value = range.end;
  symbol.value = '';
}
function selectRoute() {
  const q = route?.query ?? {};
  const linked = catalog.value.find(s => s.market === q.market && s.key === q.key);
  strategy.value = linked ? linked.market + '/' + linked.key : choices.value[0]?.value ?? '';
  if (linked && typeof q.env === 'string' && venueOptions.value.some(v => v.value === q.env)) {
    env.value = q.env;
    if (q.env === 'backtest') mainRange();
  }
}
watch(() => route?.query, () => { if (catalog.value.length) selectRoute(); });
watch(strategy, () => {
  symbol.value = '';
  if (env.value === 'backtest' && active.value?.backtest_range) mainRange();
  else env.value = active.value?.market === 'contract' ? 'all' : 'simulation';
}, { flush: 'sync' });
watch(env, (next, old) => {
  if (old === 'backtest' && next !== old && Date.parse(to.value) - Date.parse(from.value) >= 366 * 86400000) {
    from.value = getRecentStartDate(89);
    to.value = getTodayInDisplayTimezone();
  }
});
watch([strategy, env, symbol, from, to, getDisplayTimezone, account], () => {
  clear();
  loading.value = !invalid.value;
  timer = setTimeout(load, 220);
});
onMounted(load);
onBeforeUnmount(() => { disposed = true; clear(); });
</script>

<template>
  <div
    class="min-w-0 space-y-5"
    data-testid="performance-page"
  >
    <PageHeader
      title="绩效分析"
      en="Strategy Performance"
      description="按平仓时间对比不同环境的已实现收益，查看标的、方向和退出原因的贡献。"
    >
      <template #actions>
        <Button
          variant="outline"
          :disabled="loading"
          @click="load"
        >
          <RefreshCw class="size-4" />刷新
        </Button>
      </template>
    </PageHeader>
    <section class="space-y-3 rounded-xl border bg-card p-4">
      <div class="grid grid-cols-2 items-end gap-3 lg:grid-cols-6">
        <FieldSelect
          v-model="strategy"
          class="col-span-2"
          :options="choices"
          label="策略"
          data-testid="performance-strategy"
        />
        <FieldSelect
          v-model="env"
          :options="venueOptions"
          label="交易环境"
        />
        <FieldSelect
          v-if="active?.symbols.length"
          v-model="symbol"
          label="标的"
          :options="[{value: '', label:'全部标的'}, ...active.symbols.map(value => ({ value, label: value }))]"
        />
        <FieldInput
          v-else
          v-model="symbol"
          label="标的代码"
          placeholder="全部标的"
        />
        <AppDatePicker
          v-model="from"
          label="开始日期"
          :clearable="false"
        />
        <AppDatePicker
          v-model="to"
          label="结束日期"
          :clearable="false"
        />
      </div>
      <div class="flex flex-wrap items-center gap-1 text-xs text-muted-foreground">
        <span class="mr-1">{{ displayTimezoneLabel() }}</span>
        <Button
          v-for="n in [7,30,90,365]"
          :key="n"
          size="sm"
          variant="ghost"
          @click="from = getRecentStartDate(n-1); to = getTodayInDisplayTimezone()"
        >
          近 {{ n }} 天
        </Button>
        <Button
          v-if="active?.backtest_range"
          size="sm"
          variant="outline"
          @click="mainRange"
        >
          主回测区间
        </Button>
      </div>
      <p
        v-if="invalid"
        role="alert"
        class="text-sm text-destructive"
      >
        请选择有效的开始与结束日期。
      </p>
    </section>
    <section
      v-if="active?.research && (env === 'backtest' || env === 'all')"
      class="space-y-3 rounded-xl border bg-card p-4"
    >
      <h2 class="flex flex-wrap items-center gap-2 text-sm font-semibold">
        {{ active.name }}
        <span class="rounded bg-muted px-2 py-1 font-mono text-xs">{{ active.research_id }}</span>
      </h2>
      <p class="text-xs text-muted-foreground">
        审计回测 · 完整组合净值含浮盈浮亏，独立于下方筛选区间和已平仓归因。历史结果仅供研究。
      </p>
      <dl class="grid grid-cols-2 gap-3 sm:grid-cols-4 xl:grid-cols-6">
        <div
          v-for="metric in researchMetrics(active)"
          :key="metric.key"
        >
          <dt class="text-xs text-muted-foreground">
            {{ metric.title }}
          </dt>
          <dd class="font-semibold tabular-nums">
            {{ metric.value }}
          </dd>
        </div>
      </dl>
    </section>
    <section
      v-if="active?.factors?.length"
      class="flex flex-wrap items-center gap-2 rounded-xl border bg-card p-4"
    >
      <h2 class="mr-2 text-sm font-semibold">
        核心因子构成
      </h2>
      <RouterLink
        v-for="factor in active.factors"
        :key="factor.key"
        :to="{ path: '/strategies/factors', query: { market: factor.market, factor: factor.key } }"
        :aria-label="factor.name + ' · ' + factor.formula"
        class="rounded-full bg-muted px-3 py-1 text-xs hover:text-brand"
      >
        {{ factor.name }}
      </RouterLink>
    </section>
    <AppApiErrorAlert
      v-if="error"
      :error="error"
      action-label="重试"
      @action="load"
    />
    <Skeleton
      v-if="loading"
      class="h-56 w-full"
      aria-label="正在计算绩效"
    />
    <template v-if="data">
      <p
        v-for="note in data.warnings"
        :key="note"
        class="text-sm text-muted-foreground"
      >
        {{ note }}
      </p>
      <template v-if="selected">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <FieldSelect
            v-if="compared.length > 1"
            :model-value="String(index)"
            :options="compared.map(s => ({value: String(s.i), label: s.label + ' · ' + data?.currency + ' · ' + s.version}))"
            class="w-full sm:w-80"
            aria-label="查看指标与归因"
            @update:model-value="index = Number($event)"
          />
          <h2
            v-else
            class="font-semibold"
          >
            {{ label(selected) }} · {{ data.currency }}
          </h2>
          <span class="break-all text-xs text-muted-foreground">{{ version(selected) }} · {{ formatDateTime(selected.start) }} — {{ formatDateTime(selected.end) }}</span>
        </div>
        <div class="grid grid-cols-2 gap-px overflow-hidden rounded-xl border bg-border md:grid-cols-4 xl:grid-cols-6">
          <div
            v-for="[name,value,caption] in cards"
            :key="name"
            class="space-y-1 bg-card p-4"
          >
            <p class="text-xs text-muted-foreground">
              {{ name }}
            </p>
            <p class="break-words text-lg font-semibold tabular-nums">
              {{ value }}
            </p>
            <p class="text-xs text-muted-foreground">
              {{ caption }}
            </p>
          </div>
        </div>
        <section class="rounded-xl border bg-card p-4">
          <Curves
            :reports="data.reports"
            :selected="selected"
            :currency="data.currency"
          />
        </section>
      </template>
      <p
        v-else
        class="rounded-xl border border-dashed p-10 text-center text-sm text-muted-foreground"
      >
        暂无数据。所选区间内没有可核实的平仓记录。
      </p>
      <section class="space-y-3">
        <h2 class="font-semibold">
          环境对比 <span class="text-sm font-normal text-muted-foreground">点击有数据的行，切换指标与归因</span>
        </h2>
        <PerformanceTable
          :rows="comparison"
          :columns="columns"
          :active="comparison.find(r => r.i === index)"
          actionable
          @choose="$event.i >= 0 && (index = $event.i)"
        />
        <div class="space-y-1 text-xs leading-relaxed text-muted-foreground">
          <p>每次减仓或平仓计一笔。区间收益不含未平仓浮盈和划转。Paper / Live 按各仓开仓权益累计收益贡献，其余按参考本金计算。版本、开仓模式与账户运行期独立展示，年化及 Sharpe 至少需 30 天。</p>
          <p>收益扣除可核实的手续费和资金费，滑点已含在成交价中。正成本表示支出，负值表示回补。— 表示缺失或不适用。汇总捕获率为 MFE 为正的交易按开仓名义金额计算的净收益率之和除以其 MFE 之和。</p>
          <p v-if="active?.market === 'contract'">
            回测为 2026 年 1 分钟研究账本，含未平仓头寸的原研究净值与此处口径不同。浮盈浮亏按回测收盘、模拟报价或账户标记价采样。市场环境按开仓前 BTCUSDT 20 日涨跌幅 ±3% 划分。
          </p>
          <p v-else>
            <span v-if="active?.market !== 'options'">股票主回测按 2022-10-10 至 2026-12-11 日线研究账本归因，单边成本 10bp。静态成分存在幸存者偏差，2026 年数据仅供回顾。</span>
            模拟市场环境按开仓前{{ active?.market === 'CN' ? '510300.SH - 华泰柏瑞沪深300ETF' : 'SPY.US - SPDR 标普500 ETF' }} 20 个交易日涨跌幅 ±3% 划分。{{ active?.market === 'options' ? '标的每股模拟，未计算期权权利金和组合收益。' : '开仓价已换算为平仓日复权尺度。' }}
          </p>
        </div>
      </section>
      <Attribution
        v-if="selected"
        :key="index"
        :series="selected"
        :currency="data.currency"
      />
    </template>
  </div>
</template>
