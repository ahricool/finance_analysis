<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { RefreshCw } from 'lucide-vue-next';
import { contractsApi, type ContractQuote } from '@/api/contracts';
import { closeAllPositions, type CloseAllRequest, type Environment } from '@/api/cryptoStrategy';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import { liveTradeApi, type LiveSnapshot } from '@/api/liveTrade';
import { paperTradeApi, type DemoTradeControl, type PaperSnapshot } from '@/api/paperTrade';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import AppConfirmDialog from '@/components/app/AppConfirmDialog.vue';
import PageHeader from '@/components/layout/PageHeader.vue';
import TradeAlertSwitch from '@/components/market-data/TradeAlertSwitch.vue';
import { Button } from '@/components/ui/button';
import { sortNumber } from '@/composables/useTableSort';
import { formatFullDateTimeWithTimezone } from '@/utils/format';
import { signedTextClass } from '@/utils/marketTone';
import { signedValue } from '@/utils/cryptoSimulation';
import AccountActivity from './AccountActivity.vue';
import ContractExecutionPanel from './ContractExecutionPanel.vue';
import CurrentPositions from './CurrentPositions.vue';
import EquityChart from './EquityChart.vue';
import ExternalPositions from './ExternalPositions.vue';
import StrategyPeriods from './StrategyPeriods.vue';
import TradeControlCard from './TradeControlCard.vue';

// Each route owns a separate instance, including the dialog and all account requests.
const { environment } = defineProps<{ environment: Environment }>();
const live = environment === 'live';
const readControl = live ? liveTradeApi.control : paperTradeApi.tradeControl;
const setControl = live ? liveTradeApi.setControl : paperTradeApi.setTradeControl;
const snapshot = ref<LiveSnapshot | PaperSnapshot | null>(null);
const control = ref<DemoTradeControl | null>(null);
const contracts = ref(new Map<string, ContractQuote>());
const loading = ref(false);
const busy = ref(false);
const confirmingEnable = ref(false);
const failed = ref(false);
const actionError = ref<ParsedApiError | null>(null);
const closeError = ref<ParsedApiError | null>(null);
const closed = ref(false);
const strategyVersion = ref(0);
const periods = ref<InstanceType<typeof StrategyPeriods>>();
const tradeCard = ref<InstanceType<typeof TradeControlCard>>();
const view = computed(() => snapshot.value?.view);
const connected = computed(() => !failed.value && snapshot.value?.connection.status === 'CONNECTED' && !!view.value?.complete);
const statuses: Record<string, string> = {
  NOT_CONFIGURED: live ? '未配置 Live API' : '未配置 Demo API', WAITING: '等待后台同步',
  CONNECTED: live ? '同步正常' : '连接正常', AUTH_FAILED: '账户认证失败', SYNC_FAILED: '账户同步失败',
  UNAVAILABLE: '暂不可用', DEGRADED: '部分能力不可用（只读）',
};
const connectionStatus = computed(() => failed.value ? '本站连接暂不可用' : !snapshot.value ? '加载中'
  : statuses[snapshot.value.connection.status] ?? snapshot.value.connection.status);
const switchStatus = computed(() => !control.value ? '交易开关状态未知' : control.value.liquidating ? '清仓核对中'
  : control.value.enabled ? '策略自动交易已启用' : '自动交易已关闭');
const accountValues = computed(() => {
  const account = view.value?.account ?? {};
  return [
    { label: '账户权益', value: sortNumber(account.totalMarginBalance) },
    { label: '未实现盈亏', value: sortNumber(account.totalUnrealizedProfit), signed: true },
    { label: '可用余额', value: sortNumber(account.availableBalance) },
    { label: '保证金占用', value: sortNumber(account.totalInitialMargin) },
    { label: '钱包余额', value: sortNumber(account.totalWalletBalance) },
    { label: '已同步净收益', value: sortNumber(snapshot.value?.realized_net), signed: true },
  ];
});
const hasExternal = computed(() => view.value?.positions.some(row => row.source !== 'STRATEGY'));
let timer: ReturnType<typeof setTimeout>;
let stopped = false;
let generation = 0;

async function loadContracts() {
  try {
    const market = await contractsApi.snapshot();
    if (!stopped) contracts.value = new Map(market.items.map(row => [row.symbol, row]));
  } catch { /* Contract links can render from the account symbol alone. */ }
}
async function refresh() {
  if (stopped || loading.value || busy.value) return;
  clearTimeout(timer);
  const id = ++generation;
  loading.value = true;
  try {
    const result = await (live ? liveTradeApi.snapshot() : paperTradeApi.snapshot());
    if (id !== generation) return;
    const previous = control.value;
    snapshot.value = result;
    control.value = 'control' in result ? result.control : result.trade_control;
    if (failed.value) actionError.value = null;
    failed.value = false;
    if (previous?.liquidating && !control.value.liquidating) {
      closed.value = true;
      void periods.value?.refresh();
    }
    if (control.value.liquidating) closeError.value = null;
    if (control.value.enabled || view.value?.positions.length) closed.value = false;
  } catch (err) {
    if (id !== generation) return;
    failed.value = true;
    actionError.value = getParsedApiError(err);
    confirmingEnable.value = false;
    const actual = await readControl().catch(() => null);
    if (id === generation) control.value = actual;
  } finally {
    if (id === generation) {
      loading.value = false;
      timer = setTimeout(refresh, control.value?.liquidating ? 2000 : 10_000);
    }
  }
}
function refreshPage(catalog = false) {
  if (catalog) {
    void tradeCard.value?.refresh();
    void loadContracts();
  }
  void periods.value?.refresh();
  void refresh();
}
async function mutate(operation: () => Promise<DemoTradeControl>, closing = false) {
  if (busy.value || stopped) return;
  busy.value = true;
  generation++;
  loading.value = false;
  actionError.value = closeError.value = null;
  closed.value = false;
  try {
    const actual = await operation();
    if (!stopped) control.value = actual;
  } catch (err) {
    if (stopped) return;
    if (closing) closeError.value = getParsedApiError(err);
    else actionError.value = getParsedApiError(err);
    control.value = await readControl().catch(() => null);
    if (closing && control.value?.liquidating) closeError.value = null;
  } finally {
    busy.value = false;
    if (!stopped) refreshPage();
  }
}
function strategyChanged() {
  closed.value = false;
  strategyVersion.value++;
  refreshPage();
}
function changeControl(enabled: boolean) {
  if (!control.value || (enabled && (!connected.value || control.value.liquidating))) return;
  void mutate(async () => {
    await setControl(enabled);
    return readControl();
  });
}
function closeAll(request: CloseAllRequest) {
  if (!control.value || control.value.liquidating || !connected.value) return;
  void mutate(() => closeAllPositions(environment, request), true);
}
onMounted(() => { void loadContracts(); void refresh(); });
onBeforeUnmount(() => { stopped = true; generation++; clearTimeout(timer); });
</script>

<template>
  <div
    class="flex min-w-0 flex-col gap-4"
    :data-testid="environment + '-trade-page'"
  >
    <PageHeader
      :title="live ? '实盘交易' : '模拟交易'"
      :en="live ? 'Live Trade · Binance USDⓈ-M' : 'Paper Trade · Binance USDⓈ-M Demo Trading'"
    >
      <template #actions>
        <div class="flex flex-wrap items-center gap-3">
          <span
            class="rounded-md border px-3 py-1.5 text-sm font-semibold"
            :class="live ? 'border-destructive/40 bg-destructive/10 text-destructive' : 'border-brand/30 bg-brand/10 text-brand'"
          >{{ live ? 'Binance · LIVE · 真实账户' : '仅 Binance Demo' }}</span>
          <Button
            variant="outline"
            :disabled="loading || busy"
            @click="refreshPage(true)"
          >
            <RefreshCw :class="{ 'animate-spin': loading }" />刷新
          </Button>
        </div>
      </template>
    </PageHeader>
    <AppApiErrorAlert
      v-if="actionError"
      :error="actionError"
      action-label="刷新"
      @action="refreshPage(true)"
      @dismiss="actionError = null"
    />
    <section
      class="rounded-xl border bg-card"
      aria-label="账户概览"
    >
      <div class="flex flex-wrap items-center gap-x-4 gap-y-1 border-b px-4 py-2.5 text-xs text-muted-foreground">
        <span class="font-semibold text-foreground">账户概览 · USDT</span>
        <span
          class="inline-flex items-center gap-1.5"
          :data-testid="live ? 'live-connection' : 'demo-connection'"
        >
          <span
            class="size-1.5 rounded-full"
            :class="connected ? 'bg-emerald-500' : 'bg-amber-500'"
          />
          {{ connectionStatus }}{{ snapshot?.connection.reason ? ' · ' + snapshot.connection.reason : '' }}
        </span>
        <span v-if="snapshot">私有流{{ snapshot.connection.stream_connected ? '已连接' : '未连接' }}</span>
        <span class="sm:ml-auto">最后同步 {{ formatFullDateTimeWithTimezone(view?.synced_at) }}</span>
      </div>
      <p
        v-if="!connected && snapshot"
        class="px-4 pt-3 text-xs text-destructive"
      >
        账户核对未完成，以下数据可能已过期。
      </p>
      <dl class="grid grid-cols-2 gap-y-3 py-4 sm:grid-cols-3 xl:grid-cols-6">
        <div
          v-for="item in accountValues"
          :key="item.label"
          class="min-w-0 px-4 xl:border-l xl:first:border-l-0"
        >
          <dt class="text-xs text-muted-foreground">
            {{ item.label }}
          </dt>
          <dd
            class="mt-1 break-all text-lg font-semibold tabular-nums tracking-tight"
            :class="item.signed ? signedTextClass(item.value) : ''"
          >
            {{ item.signed ? signedValue(item.value) : item.value?.toFixed(2) ?? '—' }}
          </dd>
        </div>
      </dl>
    </section>
    <div class="grid min-w-0 gap-4 lg:grid-cols-[minmax(17rem,0.8fr)_minmax(0,2fr)]">
      <TradeControlCard
        ref="tradeCard"
        :environment="environment"
        :heading="live ? '自动交易' : 'Demo 交易总开关'"
        :enabled="control?.enabled ?? false"
        :disabled="loading || busy || !control || (!control.enabled && (!connected || Boolean(control.liquidating)))"
        :liquidating="busy || control?.liquidating"
        :status="switchStatus"
        @strategy-changed="strategyChanged"
        @change="enabled => enabled && live ? (confirmingEnable = true) : changeControl(enabled)"
      >
        <TradeAlertSwitch :venue="environment" />
      </TradeControlCard>
      <EquityChart
        class="max-lg:order-last"
        :environment="environment"
        :points="snapshot?.equity ?? []"
        :switches="snapshot?.strategy_switches ?? []"
        :unit="live ? 'USDT / USD' : 'USDT'"
      />
      <CurrentPositions
        class="lg:col-span-2"
        :environment="environment"
        :contracts="contracts"
        :view="view"
        :busy="busy"
        :liquidating="control?.liquidating"
        :connected="connected && !!control"
        @close-all="closeAll"
      >
        <AppApiErrorAlert
          v-if="closeError"
          :error="closeError"
          @dismiss="closeError = null"
        />
        <p
          v-if="closed && connected && !view?.open_orders?.length && !view?.open_algos?.length"
          role="status"
          class="text-sm text-muted-foreground"
        >
          已核对空仓，自动交易保持关闭。可在上方切换策略。
        </p>
      </CurrentPositions>
    </div>
    <AppConfirmDialog
      v-if="live"
      v-model:open="confirmingEnable"
      title="开启实盘自动交易"
      description="所选策略将按账户权益的目标比例向币安真实账户下单。"
      confirm-text="确认开启"
      @confirm="changeControl(true)"
    />
    <ExternalPositions
      v-if="hasExternal"
      :positions="view?.positions ?? []"
      :complete="connected"
      :contracts="contracts"
    />
    <AccountActivity
      :snapshot="snapshot"
      :contracts="contracts"
    />
    <StrategyPeriods
      ref="periods"
      :environment="environment"
      :enabled="control?.enabled"
      :liquidating="control?.liquidating"
    />
    <ContractExecutionPanel
      :key="strategyVersion"
      :environment="environment"
      :liquidating="control?.liquidating"
    />
  </div>
</template>
