<script setup lang="ts">
import { computed, defineAsyncComponent, ref, shallowRef, watch } from 'vue';
import { RouterLink, useRoute, useRouter } from 'vue-router';
import { useMarketStore } from '@/stores/marketStore';
import { fetchLibrary, type Library, type Value } from '@/api/factors';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import { useMarket } from '@/composables/useMarket';
import { useTableSort } from '@/composables/useTableSort';
import { formatPercent } from '@/utils/number';
import { formatDateTime } from '@/utils/format';
import PageHeader from '@/components/layout/PageHeader.vue';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import FieldSelect from '@/components/forms/FieldSelect.vue';
import FieldInput from '@/components/forms/FieldInput.vue';
import SortableTableHeader from '@/components/stocks/SortableTableHeader.vue';
import { Table, TableHeader, TableBody, TableRow, TableCell } from '@/components/ui/table';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Skeleton } from '@/components/ui/skeleton';
import { Tabs, TabsList, TabsTrigger, TabsContent } from '@/components/ui/tabs';

const Chart = defineAsyncComponent(() => import('@/components/factors/FactorChart.vue'));
const route = useRoute();
const router = useRouter();
const store = useMarketStore();
const { market: stockMarket } = useMarket();
const markets = { CN: 'A 股', US: '美股', PERP: '合约' };
const market = computed(() => route.query.market === 'PERP' ? 'PERP' : stockMarket.value);
function changeMarket(next: string) {
  if (next === market.value) return;
  if (next === 'CN' || next === 'US') store.setMarket(next);
  void router.replace({ query: { ...route.query, market: next, factor: undefined } });
}
function strategyLink(id: string) {
  const [market, key] = id.split('/');
  return { path: '/strategies/performance', query: { market, key, env: 'backtest' } };
}
watch(() => route.query.factor, key => focus(typeof key === 'string' ? key : ''));
const library = shallowRef<Library>();
const error = shallowRef<ParsedApiError>();
const loading = ref(false);
const query = ref('');
const category = ref('');
const filter = ref('');
const selected = ref('');
const horizon = ref('1');
const pool = ref('trend');
const phase = ref<'train' | 'test'>('test');
const offset = ref(0);
const record = computed(() => library.value?.record);
const result = computed(() => record.value?.result);
const audit = computed(() => result.value?.audit);
const history = computed(() => library.value?.history.map(r => ({ value: r.id, label: formatDateTime(r.created) + (r.failure ? ' · 失败' : ' · 完成') })) ?? []);
let generation = 0;
async function load(run?: string, page = 0) {
  const token = ++generation;
  loading.value = true;
  error.value = undefined;
  try {
    const data = await fetchLibrary(market.value, page, run);
    if (token !== generation) return;
    library.value = data;
    offset.value = page;
    pool.value = 'trend';
    horizon.value = String(data.record.plan.horizons[0]);
    selected.value = typeof route.query.factor === 'string' ? route.query.factor : '';
    query.value = category.value = filter.value = '';
  } catch (e) {
    if (token === generation) error.value = getParsedApiError(e);
  } finally {
    if (token === generation) loading.value = false;
  }
}
watch(market, () => { library.value = undefined; void load(); }, { immediate: true });
const definitions = computed(() => new Map([...library.value?.catalog ?? [], ...record.value?.catalog ?? []].map(f => [f.key, f])));
const name = (k: string) => definitions.value.get(k)?.name ?? k;
const categories = computed(() => ['', ...new Set([...definitions.value.values()].map(f => f.category)), '组合'].map(value => ({ value, label: value || '全部分类' })));
const fmt = (x?: Value) => x == null ? '—' : x.toFixed(3);
const pct = (x?: Value) => formatPercent(x, { digits: 2, signed: true });
const rows = computed(() => {
  const items = result.value?.items ?? [];
  const combos = items.filter(f => f.members.length > 1);
  return [...definitions.value.keys(), ...combos.map(x => x.key)].map(key => {
    const study = items.find(i => i.key === key);
    const finding = pool.value === 'ndx' && study?.ndx ? { ...study, ...study.ndx } : study;
    const factor = definitions.value.get(key);
    const metric = finding?.[phase.value].find(m => m.horizon === +horizon.value);
    return { key, finding, factor, metric, category: factor?.category ?? '组合',
      name: factor?.name ?? finding?.members.map(name).join(' + ') ?? key, rank: metric?.rank_ic };
  });
});
const visible = computed(() => rows.value.filter(row =>
  (!category.value || category.value === row.category)
  && (filter.value === 'tested' ? row.finding : filter.value === 'pending' ? !row.finding : filter.value === 'applicable' ? row.factor?.markets.includes(market.value) || !row.factor : true)
  && [row.name, row.key, row.factor?.description, row.category].join(' ').toLowerCase().includes(query.value.trim().toLowerCase())));
const table = useTableSort(() => visible.value, (row, key) => row[key as 'name' | 'category' | 'rank']);
table.sortKey = 'rank';
table.direction = 'desc';
const current = computed(() => table.sorted.find(r => r.key === selected.value) ?? table.sorted[0]);
const finding = computed(() => current.value?.finding);
const metric = computed(() => current.value?.metric);
const factor = computed(() => current.value?.factor);
const linkedStrategies = computed(() => (factor.value?.strategies ?? [])
  .filter(id => id.split('/')[0] === (market.value === 'PERP' ? 'contract' : market.value)));
const simulation = computed(() => finding.value?.simulation);
const combos = computed(() => rows.value.filter(r => r.finding?.simulation));
const metrics = computed(() => {
  const m = metric.value;
  if (!m) return [];
  const timing = factor.value?.mode === 'time';
  return [['IC', fmt(m.ic)], ['Rank IC', fmt(m.rank_ic)], ['ICIR', fmt(m.icir)], ['正 IC 占比', formatPercent(m.positive)],
    [timing ? '高低状态差' : '多空毛收益', pct(m.spread)], [timing ? '择时净收益' : '多空净收益', pct(m.net)], ['目标换手', formatPercent(m.turnover)], ['有效期数', m.periods]];
});
function focus(key: string) {
  category.value = filter.value = query.value = '';
  selected.value = key;
}
</script>
<template>
  <div class="min-w-0 space-y-4">
    <PageHeader
      title="因子库"
      section="策略"
      description="查看因子定义、分期表现和组合验证结果。所有模拟独立记账。"
    >
      <template #actions>
        <FieldSelect
          class="w-24"
          aria-label="因子市场"
          :model-value="market"
          :options="Object.entries(markets).map(([value,label]) => ({value,label}))"
          @update:model-value="changeMarket"
        />
        <div
          v-if="record"
          class="flex flex-wrap items-center gap-2"
        >
          <Button
            v-if="offset"
            size="sm"
            variant="outline"
            @click="load(undefined, offset - 20)"
          >
            较新
          </Button>
          <FieldSelect
            aria-label="历史研究记录"
            :model-value="record.id"
            :options="history"
            @update:model-value="load($event, offset)"
          />
          <Button
            v-if="library?.more"
            size="sm"
            variant="outline"
            @click="load(undefined, offset + 20)"
          >
            较早
          </Button>
        </div>
      </template>
    </PageHeader>
    <AppApiErrorAlert
      v-if="error"
      :error="error"
      action-label="重试"
      @action="load()"
      @dismiss="error = undefined"
    />
    <Skeleton
      v-if="loading"
      class="h-72 w-full"
    />
    <template v-else-if="record">
      <div
        v-if="record.failure"
        role="alert"
        class="rounded-lg border p-4 text-destructive"
      >
        研究失败 · {{ record.failure }}
      </div>
      <section
        v-if="audit"
        class="rounded-xl border bg-card p-4 text-sm"
      >
        <div class="flex flex-wrap items-center gap-x-5 gap-y-2 font-medium tabular-nums">
          <Badge variant="secondary">
            {{ markets[market] }} · {{ audit.symbol_count }} 只
          </Badge>
          <span>{{ record.plan.start }} 至 {{ audit.last }}</span>
          <span>{{ record.plan.split }} 起验证</span>
          <span>成分覆盖 {{ audit.observed }} / {{ audit.sessions }} 日</span>
          <span>{{ market === 'PERP' ? '分合约费率、滑点与资金费' : '单边 ' + record.plan.cost + ' bp' }}</span>
        </div>
        <p class="mt-2 text-muted-foreground">
          {{ result?.warning }}
        </p>
      </section>
      <Tabs
        default-value="library"
        class="min-w-0 gap-4"
      >
        <TabsList class="max-w-full">
          <TabsTrigger value="library">
            因子与排名
          </TabsTrigger>
          <TabsTrigger value="pairs">
            组合研究
          </TabsTrigger>
          <TabsTrigger value="history">
            研究记录
          </TabsTrigger>
        </TabsList>
        <TabsContent
          value="library"
          class="min-w-0 space-y-4"
        >
          <div class="flex flex-wrap items-center gap-2">
            <FieldInput
              v-model="query"
              aria-label="搜索因子"
              placeholder="搜索名称、标识或说明"
              class="min-w-44 grow"
            />
            <FieldSelect
              v-model="category"
              aria-label="分类"
              :options="categories"
            />
            <FieldSelect
              v-model="filter"
              aria-label="评价状态"
              :options="[{value:'',label:'全部因子'}, {value:'tested',label:'本轮已评'}, {value:'pending',label:'本轮未评'}, {value:'applicable',label:'本市场适用'}]"
            />
            <FieldSelect
              v-if="result?.items.some(i => i.ndx)"
              v-model="pool"
              aria-label="研究样本池"
              :options="[{value:'trend',label:'美股趋势池'}, {value:'ndx',label:'纳指 100 子集'}]"
            />
            <FieldSelect
              :model-value="phase"
              aria-label="样本区间"
              :options="[{value:'test',label:'验证期'}, {value:'train',label:'训练期'}]"
              @update:model-value="phase = $event === 'train' ? 'train' : 'test'"
            />
            <FieldSelect
              v-model="horizon"
              aria-label="预测周期"
              :options="record.plan.horizons.map(h => ({value:String(h),label:h+' 日'}))"
            />
          </div>
          <div class="grid min-w-0 items-start gap-4 xl:grid-cols-[minmax(370px,2fr)_minmax(0,3fr)]">
            <section class="min-w-0 overflow-hidden rounded-xl border bg-card">
              <Table container-class="max-h-[680px]">
                <TableHeader class="sticky top-0 z-10 bg-card">
                  <TableRow>
                    <SortableTableHeader
                      label="因子"
                      v-bind="table.header('name')"
                    />
                    <SortableTableHeader
                      label="分类"
                      v-bind="table.header('category')"
                    />
                    <SortableTableHeader
                      label="Rank IC"
                      align="right"
                      v-bind="table.header('rank')"
                    />
                  </TableRow>
                </TableHeader>
                <TableBody>
                  <TableRow
                    v-for="r in table.sorted"
                    :key="r.key"
                    :data-state="current?.key === r.key ? 'selected' : undefined"
                    class="cursor-pointer"
                    @click="selected = r.key"
                  >
                    <TableCell class="pl-4">
                      <button
                        class="text-left font-medium hover:underline"
                        :aria-pressed="current?.key === r.key"
                        @click="selected = r.key"
                      >
                        {{ r.name }}<span class="block text-xs font-normal text-muted-foreground">{{ r.key }}</span>
                      </button>
                    </TableCell>
                    <TableCell class="px-4 text-muted-foreground">
                      {{ r.category }}
                    </TableCell>
                    <TableCell class="pr-4 text-right font-mono">
                      {{ fmt(r.rank) }}
                    </TableCell>
                  </TableRow>
                </TableBody>
              </Table>
              <p
                v-if="!current"
                class="p-8 text-center text-muted-foreground"
              >
                没有匹配的因子
              </p>
            </section>
            <article
              v-if="current"
              class="min-w-0 space-y-5 rounded-xl border bg-card p-4 text-sm sm:p-5"
            >
              <h2 class="flex flex-wrap items-center gap-2 text-lg font-semibold">
                {{ current.name }}
                <Badge variant="outline">
                  {{ factor ? 'v' + factor.version : '等权组合' }}
                </Badge>
                <Badge
                  v-if="factor"
                  variant="secondary"
                >
                  {{ factor.mode === 'time' ? '时序' : '截面' }}
                </Badge>
              </h2>
              <div
                v-if="factor"
                class="space-y-2"
              >
                <p>{{ factor.description }}</p>
                <p class="rounded-md bg-muted p-3 font-mono">
                  {{ factor.formula }}
                </p>
                <p class="text-xs text-muted-foreground">
                  {{ factor.markets.join(' / ') }} · {{ factor.inputs.join('、') }}
                  <span
                    v-for="(v,k) in {...factor.params,...record.plan.params[factor.key]}"
                    :key="k"
                  > · {{ k }} = {{ v }}</span>
                </p>
                <div
                  v-if="linkedStrategies.length"
                  class="flex flex-wrap items-center gap-2"
                >
                  <span class="text-xs text-muted-foreground">关联活跃策略 · {{ markets[market] }} ({{ linkedStrategies.length }})</span>
                  <RouterLink
                    v-for="id in linkedStrategies"
                    :key="id"
                    :to="strategyLink(id)"
                    class="max-w-full rounded-full bg-muted px-3 py-1 font-mono text-xs break-all hover:text-brand"
                  >
                    {{ id.split('/')[1] }}
                  </RouterLink>
                </div>
              </div>
              <p v-else>
                训练期筛选 · 各因子截面 2.5% 双尾缩尾后标准化，等权相加。
              </p>
              <div
                v-for="r in combos.filter(c => c.finding?.members.includes(current!.key))"
                :key="r.key"
              >
                关联模拟策略 · <button
                  class="text-brand underline"
                  @click="focus(r.key)"
                >
                  {{ r.name }} 前 20 等权
                </button>
              </div>
              <p
                v-if="!finding"
                class="text-muted-foreground"
              >
                本轮未评价该因子，暂无研究结论。
              </p>
              <template v-else-if="metric">
                <p
                  v-if="pool === 'trend'"
                  class="border-l-2 border-brand pl-3"
                >
                  {{ record.plan.horizons[0] }} 日结论 · {{ finding.conclusion }}
                </p>
                <dl class="grid grid-cols-2 gap-3 rounded-lg bg-muted/50 p-3 sm:grid-cols-4">
                  <div
                    v-for="[k,v] in metrics"
                    :key="k"
                  >
                    <dt class="text-xs text-muted-foreground">
                      {{ k }}
                    </dt><dd class="mt-1 font-mono text-base">
                      {{ v }}
                    </dd>
                  </div>
                </dl>
                <p class="text-xs leading-6 text-muted-foreground">
                  有效收益配对 {{ metric.paired }} / {{ metric.eligible }} · 同日环境 Rank IC
                  <span
                    v-for="(v,k) in metric.regimes"
                    :key="k"
                  > · {{ k }} {{ fmt(v) }}</span><br>
                  <span v-if="!combos.length">曲线均匀抽样，ICIR 与正值占比按秩相关统计。择时因子仅报告可定义的指标。</span>
                  <span v-else-if="factor?.mode === 'time'">近 20 期历史分位分组，择时取高组多头、低组空头，按时间块评价稳定性。</span>
                  <span v-else>多空收益按高组减低组取均值，扣双腿目标换手成本。</span>
                  多日持有期有重叠，未计融券约束。
                </p>
                <Chart
                  heading="IC 变化"
                  :labels="metric.curve.map(x => x.day)"
                  :lines="[{name:'IC',data:metric.curve.map(x=>x.ic)}]"
                />
                <Chart
                  heading="分组远期收益（%）"
                  :labels="metric.curve.map(x => x.day)"
                  :lines="[0,1,2,3,4].map(i => ({name:'Q'+(i+1), data:metric!.curve.map(x=>x.groups[i] == null ? null : +(x.groups[i]*100).toFixed(3))}))"
                />
                <Chart
                  heading="预测衰减 · Rank IC"
                  :labels="finding.train.map(m=>m.horizon+' 日')"
                  :lines="[{name:'训练期',data:finding.train.map(m=>m.rank_ic)},{name:'验证期',data:finding.test.map(m=>m.rank_ic)}]"
                />
                <Chart
                  v-if="simulation"
                  heading="独立模拟 · 前 20 等权净值"
                  :labels="simulation[phase].ledger.map(d=>d.day)"
                  :lines="[{name:'组合', data:simulation[phase].ledger.map(d=>d.nav)}, {name:'同池等权',data:result!.benchmark[phase].ledger.map(d=>d.nav)}]"
                />
              </template>
            </article>
          </div>
        </TabsContent>
        <TabsContent
          value="pairs"
          class="min-w-0 space-y-4"
        >
          <template v-if="result?.correlation.keys.length">
            <div class="grid min-w-0 gap-4 lg:grid-cols-2">
              <section class="min-w-0 rounded-xl border bg-card p-4">
                <Chart
                  :heading="market === 'US' ? '美股趋势池训练期 · 日截面秩相关均值' : '训练期相关性 · 日截面秩相关均值'"
                  :matrix="result.correlation"
                  :labels="result.correlation.keys.map(name)"
                />
              </section>
              <section class="space-y-3 text-sm">
                <h2 class="text-lg font-semibold">
                  {{ combos.length ? '独立模拟验证' : '基准表现' }}
                </h2>
                <p v-if="!combos.length">
                  基准持有收益 · 训练 {{ pct(result.benchmark.train.total) }} · 验证 {{ pct(result.benchmark.test.total) }}
                </p>
                <p
                  v-else
                  class="leading-6 text-muted-foreground"
                >
                  收盘评分，次日开盘调至前 20 等权。分段空仓起步，末日开盘清算。验证期同池等权 {{ pct(result.benchmark.test.total) }}。
                </p>
                <article
                  v-for="x in combos"
                  :key="x.key"
                  class="space-y-2 rounded-xl border bg-card p-4"
                >
                  <template v-if="x.finding?.simulation">
                    <h3 class="font-medium">
                      {{ x.name }}
                    </h3>
                    <p>{{ x.finding.conclusion }}</p>
                    <p>训练 {{ pct(x.finding.simulation.train.total) }} · 验证 {{ pct(x.finding.simulation.test.total) }} · 最大回撤 {{ pct(x.finding.simulation.test.drawdown) }}</p>
                    <p>双倍成本 {{ pct(x.finding.simulation.stress) }} · 前 15 / 25 {{ x.finding.simulation.neighbors.map(pct).join(' / ') }}</p>
                    <p class="text-xs text-muted-foreground">
                      受阻 {{ x.finding.simulation.test.blocked }} 次 · 缺价持仓 {{ x.finding.simulation.test.stale }} 股日 · 期末未清 {{ x.finding.simulation.test.remaining }} 只
                    </p>
                  </template>
                </article>
              </section>
            </div>
            <h2
              v-if="result.correlation.trials.length"
              class="font-semibold"
            >
              全部 {{ result.correlation.trials.length }} 对试验
            </h2>
            <p
              v-if="result.correlation.trials.length"
              class="text-sm text-muted-foreground"
            >
              先排除平均绝对秩相关 ≥ 0.5 的组合，再按训练期 {{ record.plan.horizons[0] }} 日 Rank IC 相对更强单因子的增量取前两对，保留负例。
            </p>
            <ul class="grid gap-2 text-sm sm:grid-cols-2 xl:grid-cols-3">
              <li
                v-for="trial in result.correlation.trials"
                :key="trial.keys.join()"
                class="space-y-1 rounded-lg border p-3"
              >
                <strong>{{ trial.keys.map(name).join(' + ') }}</strong>
                <p>平均 |ρ| {{ fmt(trial.correlation) }} · 增量 {{ fmt(trial.gain) }}</p>
                <p class="text-muted-foreground">
                  {{ trial.selected ? '已模拟 · ' : '' }}{{ trial.reason }}
                </p>
              </li>
            </ul>
          </template>
          <p v-else>
            暂无组合评价
          </p>
        </TabsContent>
        <TabsContent
          value="history"
          class="space-y-4 text-sm"
        >
          <div class="space-y-2 break-all rounded-xl border bg-card p-4">
            <h2 class="font-semibold">
              实验 {{ record.id }}
            </h2>
            <p>{{ formatDateTime(record.created) }} · {{ record.market }} · {{ record.failure || '计算完成' }}</p>
            <template v-if="audit">
              <p>数据自 {{ audit.first }} 起 · {{ audit.sources }}</p>
              <p>缺少当日成分的交易日 · {{ audit.missing.join('、') || '无' }}</p>
              <p
                v-for="text in audit.warnings"
                :key="text"
              >
                {{ text }}
              </p>
            </template>
            <p>输入 SHA256 · {{ record.digest ?? '未取得' }}</p>
            <p>研究假设 · {{ record.plan.hypothesis }}</p>
            <p>环境 · {{ record.environment }}</p>
            <p>参数 · {{ record.plan }}</p>
          </div>
          <Button
            v-for="item in history"
            :key="item.value"
            variant="outline"
            class="mr-2"
            @click="load(item.value,offset)"
          >
            {{ item.label }}
          </Button>
        </TabsContent>
      </Tabs>
    </template>
  </div>
</template>
