<script setup lang="ts">
import PageHeader from '@/components/layout/PageHeader.vue';
import SortableTableHeader from '@/components/stocks/SortableTableHeader.vue';
import { useTableSort, sortField, sortTime } from '@/composables/useTableSort';
import IndicatorHelpLabel from '@/components/app/IndicatorHelpLabel.vue';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import { tasksApi, type TaskRunQuery } from '@/api/tasks';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import AppConfirmDialog from '@/components/app/AppConfirmDialog.vue';
import AppDatePicker from '@/components/app/AppDatePicker.vue';
import AppPagination from '@/components/app/AppPagination.vue';
import LoadingButton from '@/components/app/LoadingButton.vue';
import { taskNavItems } from '@/config/mainNav';
import ModuleLayout from '@/components/layout/ModuleLayout.vue';
import ScheduledTaskDetailDialog from '@/components/tasks/ScheduledTaskDetailDialog.vue';
import TaskRunDetailDialog from '@/components/tasks/TaskRunDetailDialog.vue';
import {
  DEFAULT_RUN_STATUS_FILTERS,
  TASK_STATUS_OPTIONS,
  formatDuration,
  isJobInFlight,
  runStatusLabel,
  runStatusVariant,
  truncateText,
} from '@/components/tasks/taskPresentation';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from '@/components/ui/empty';
import { Input } from '@/components/ui/input';
import { Skeleton } from '@/components/ui/skeleton';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { useAuthStore } from '@/stores/authStore';
import type {
  ScheduledSyncMode,
  ScheduledTask,
  TaskRun,
  TaskRunDetail,
  TaskStatus,
} from '@/types/tasks';
import { formatDateTimeInDisplayTimezone, getDisplayTimezone, localDateTimeToUtcIso } from '@/utils/format';
import { Loader2, RefreshCcw, Search, SlidersHorizontal } from 'lucide-vue-next';
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { toast } from 'vue-sonner';

type TaskTab = 'scheduled' | 'runs';

const authStore = useAuthStore();
const route = useRoute();
const router = useRouter();

const scheduledItems = ref<ScheduledTask[]>([]);
const scheduledLoading = ref(false);
const scheduledHasLoaded = ref(false);
const scheduledError = ref<ParsedApiError | null>(null);
const scheduledDetail = ref<ScheduledTask | null>(null);
const pendingJob = ref<ScheduledTask | null>(null);
const pendingSyncMode = ref<ScheduledSyncMode | null>(null);
const runningJobId = ref<string | null>(null);

const runs = ref<TaskRun[]>([]);
const runsTotal = ref(0);
const runsPage = ref(1);
const runsPageSize = ref(20);
const runsLoading = ref(false);
const runsHasLoaded = ref(false);
const runsError = ref<ParsedApiError | null>(null);
const runsOverviewTotal = ref(0);
const runsOverviewStats = ref<Record<string, number>>({});

let keywordTimer: ReturnType<typeof setTimeout> | null = null;
let runsRequestId = 0;

const detail = ref<TaskRunDetail | null>(null);
const detailOpen = ref(false);
const detailLoading = ref(false);
const detailError = ref<ParsedApiError | null>(null);

const filters = reactive({
  statuses: [...DEFAULT_RUN_STATUS_FILTERS] as TaskStatus[],
  taskType: '',
  keyword: '',
  startedFrom: '',
  startedTo: '',
});

const isAdmin = computed(() => authStore.currentUser?.role === 'admin');
const activeTab = computed<TaskTab>(() => (route.path.endsWith('/scheduled') ? 'scheduled' : 'runs'));
const totalPages = computed(() => Math.max(1, Math.ceil(runsTotal.value / runsPageSize.value)));
const pageError = computed(() => (activeTab.value === 'scheduled' ? scheduledError.value : runsError.value));
const scheduledInitialLoading = computed(() => scheduledLoading.value && !scheduledHasLoaded.value);
const scheduledRefreshing = computed(() => scheduledLoading.value && scheduledHasLoaded.value);
const runsInitialLoading = computed(() => runsLoading.value && !runsHasLoaded.value);
const runsRefreshing = computed(() => runsLoading.value && runsHasLoaded.value);

const navItems = computed(() => taskNavItems.filter((item) => !item.adminOnly || isAdmin.value));

const scheduledOverview = computed(() => {
  let ok = 0;
  let running = 0;
  let issue = 0;
  for (const job of scheduledItems.value) {
    if (isJobInFlight(job)) {
      running += 1;
      continue;
    }
    if (
      job.schedulerStatus === 'paused'
      || job.schedulerStatus === 'unavailable'
      || job.latestRun?.status === 'failed'
      || job.latestRun?.status === 'partial'
    ) {
      issue += 1;
      continue;
    }
    ok += 1;
  }
  return { total: scheduledItems.value.length, ok, running, issue };
});

const runOverview = computed(() => ({
  total: runsOverviewTotal.value,
  running:
    (runsOverviewStats.value.processing || 0)
    + (runsOverviewStats.value.pending || 0)
    + (runsOverviewStats.value.retrying || 0),
  success: runsOverviewStats.value.completed || 0,
  failed: (runsOverviewStats.value.failed || 0) + (runsOverviewStats.value.partial || 0),
}));

const selectedStatusesLabel = computed(() => {
  if (!filters.statuses.length || filters.statuses.length === TASK_STATUS_OPTIONS.length) {
    return '全部状态';
  }
  if (filters.statuses.length === 1) {
    return TASK_STATUS_OPTIONS.find((item) => item.value === filters.statuses[0])?.label || '已筛选';
  }
  return `已选 ${filters.statuses.length} 项`;
});

const confirmTitle = computed(() => {
  const job = pendingJob.value;
  if (!job) return '立即执行任务';
  if (pendingSyncMode.value === 'full') return `全量同步：${job.name}`;
  if (pendingSyncMode.value === 'incremental') return `增量同步：${job.name}`;
  return `立即执行：${job.name}`;
});

const confirmDescription = computed(() => {
  const job = pendingJob.value;
  if (!job) return '';
  if (pendingSyncMode.value === 'full') {
    return `确认立即执行“${job.name}”全量同步吗？全量同步会覆盖该任务覆盖范围内的全部历史数据，耗时更长、成本更高。任务将在后台运行，执行结果可在执行记录中查看。`;
  }
  if (pendingSyncMode.value === 'incremental') {
    return `确认立即执行“${job.name}”增量同步吗？任务将在后台运行，执行结果可在执行记录中查看。`;
  }
  return `确认立即执行“${job.name}”吗？任务将在后台运行，执行结果可在执行记录中查看。`;
});

function dateStartIso(value: string): string {
  return localDateTimeToUtcIso(`${value}T00:00:00`);
}

function dateEndIso(value: string): string {
  // The API uses an inclusive PostgreSQL timestamp bound (microsecond precision).
  return localDateTimeToUtcIso(`${value}T23:59:59`).replace('.000Z', '.999999Z');
}

function lastRunTime(job: ScheduledTask): string {
  return formatDateTimeInDisplayTimezone(job.latestRun?.finishedAt || job.latestRun?.startedAt);
}

function runStartTime(run: TaskRun): string {
  return formatDateTimeInDisplayTimezone(run.startedAt || run.createdAt);
}

function buildRunQuery(page = runsPage.value): TaskRunQuery {
  return {
    page,
    pageSize: runsPageSize.value,
    status: filters.statuses.join(',') || undefined,
    taskType: filters.taskType.trim() || undefined,
    keyword: filters.keyword.trim() || undefined,
    startedFrom: filters.startedFrom ? dateStartIso(filters.startedFrom) : undefined,
    startedTo: filters.startedTo ? dateEndIso(filters.startedTo) : undefined,
  };
}

function buildOverviewQuery(): TaskRunQuery {
  return { page: 1, pageSize: 1 };
}

function clearKeywordTimer() {
  if (keywordTimer) {
    clearTimeout(keywordTimer);
    keywordTimer = null;
  }
}

function scheduleKeywordApply() {
  clearKeywordTimer();
  keywordTimer = setTimeout(() => {
    keywordTimer = null;
    void loadRuns(1);
  }, 400);
}

function applyKeywordImmediately() {
  clearKeywordTimer();
  void loadRuns(1);
}

async function loadScheduled() {
  if (!isAdmin.value) return;
  scheduledLoading.value = true;
  scheduledError.value = null;
  try {
    scheduledItems.value = (await tasksApi.getScheduledTasks()).items;
  } catch (err) {
    scheduledError.value = getParsedApiError(err);
  } finally {
    scheduledLoading.value = false;
    scheduledHasLoaded.value = true;
  }
}

async function loadRunsOverview() {
  try {
    const res = await tasksApi.getTaskRuns(buildOverviewQuery());
    runsOverviewTotal.value = res.total;
    runsOverviewStats.value = res.statistics || {};
  } catch {
    // Keep the last successful overview. List errors remain the page-level signal.
  }
}

async function loadRuns(page = runsPage.value) {
  const id = ++runsRequestId;
  runsLoading.value = true;
  runsError.value = null;
  try {
    const res = await tasksApi.getTaskRuns(buildRunQuery(page));
    if (id !== runsRequestId) return;
    runs.value = res.items;
    runsTotal.value = res.total;
    runsPage.value = res.page;
    runsPageSize.value = res.pageSize;
  } catch (err) {
    if (id !== runsRequestId) return;
    runsError.value = getParsedApiError(err);
  } finally {
    if (id === runsRequestId) {
      runsLoading.value = false;
      runsHasLoaded.value = true;
    }
  }
}

function refreshCurrent() {
  if (activeTab.value === 'scheduled') {
    void loadScheduled();
    return;
  }
  void loadRunsOverview();
  void loadRuns(runsPage.value);
}

function resetFilters() {
  filters.statuses = [...DEFAULT_RUN_STATUS_FILTERS];
  filters.taskType = '';
  filters.keyword = '';
  filters.startedFrom = '';
  filters.startedTo = '';
  void loadRuns(1);
}

function requestJobRun(job: ScheduledTask, syncMode: ScheduledSyncMode | null) {
  pendingJob.value = job;
  pendingSyncMode.value = syncMode;
  scheduledDetail.value = null;
}

function closeScheduledDetail() {
  scheduledDetail.value = null;
}

function cancelConfirm() {
  if (runningJobId.value) {
    pendingJob.value = null;
    pendingSyncMode.value = null;
    return;
  }
  const job = pendingJob.value;
  pendingJob.value = null;
  pendingSyncMode.value = null;
  if (job) scheduledDetail.value = job;
}

async function confirmRunScheduled() {
  if (!pendingJob.value) return;
  const job = pendingJob.value;
  const syncMode = pendingSyncMode.value;
  runningJobId.value = job.jobId;
  scheduledError.value = null;
  pendingJob.value = null;
  pendingSyncMode.value = null;
  scheduledDetail.value = null;
  try {
    await tasksApi.runScheduledTask(job.jobId, syncMode ?? undefined);
    const modeLabel =
      syncMode === 'full' ? '全量同步' : syncMode === 'incremental' ? '增量同步' : '';
    toast.success(`${modeLabel ? `${modeLabel}任务` : '任务'}已提交，可在执行记录中查看进度`);
    await loadScheduled();
  } catch (err) {
    scheduledError.value = getParsedApiError(err);
  } finally {
    runningJobId.value = null;
  }
}

async function openRunDetail(item: TaskRun) {
  detailOpen.value = true;
  detail.value = null;
  detailError.value = null;
  detailLoading.value = true;
  try {
    detail.value = await tasksApi.getTaskRunDetail(item.taskId);
  } catch (err) {
    detailError.value = getParsedApiError(err);
  } finally {
    detailLoading.value = false;
  }
}

function closeRunDetail() {
  detailOpen.value = false;
  detail.value = null;
  detailError.value = null;
}

function toggleStatus(status: TaskStatus, checked: boolean) {
  if (checked) {
    if (!filters.statuses.includes(status)) filters.statuses = [...filters.statuses, status];
  } else if (filters.statuses.length > 1) {
    filters.statuses = filters.statuses.filter((item) => item !== status);
  }
  void loadRuns(1);
}

function dismissPageError() {
  scheduledError.value = null;
  runsError.value = null;
}

function routeToDefaultIfNeeded() {
  if (route.path === '/tasks') {
    void router.replace(isAdmin.value ? '/tasks/scheduled' : '/tasks/runs');
    return;
  }
  if (route.path.endsWith('/scheduled') && !isAdmin.value) {
    void router.replace('/tasks/runs');
  }
}

watch(getDisplayTimezone, () => {
  if (route.path.endsWith('/runs') && (filters.startedFrom || filters.startedTo)) void loadRuns(1);
});

watch(
  () => [route.path, isAdmin.value] as const,
  () => {
    routeToDefaultIfNeeded();
    if (route.path.endsWith('/scheduled') && isAdmin.value) void loadScheduled();
    if (route.path.endsWith('/runs')) {
      void loadRunsOverview();
      void loadRuns(1);
    }
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  clearKeywordTimer();
});

const scheduleTable = useTableSort(() => scheduledItems.value, (row, key) => {
  if (key === 'latestRun') return sortTime(row.latestRun?.finishedAt || row.latestRun?.startedAt);
  if (key === 'nextRunTime') return sortTime(row.nextRunTime);
  return sortField(row, key);
});
// Run history is genuinely server-paginated; its API has no global sorting parameters.

</script>

<template>
  <div class="page-shell">
    <ModuleLayout
      :items="navItems"
      :active-key="activeTab"
      label="任务中心导航"
    >
      <PageHeader
        :title="activeTab === 'scheduled' ? '定时任务' : '执行记录'"
        :en="activeTab === 'scheduled' ? 'Scheduled Tasks' : 'Task Runs'"
        :description="activeTab === 'scheduled'
          ? '查看任务的运行计划、最近结果与下次执行时间，打开详情可手动运行任务。'
          : isAdmin
            ? '查看系统与用户任务的执行进度、耗时和结果，按状态或日期定位失败原因。'
            : '查看自己的任务执行进度、耗时和结果，按状态或日期定位失败原因。'"
      >
        <template #actions>
          <LoadingButton
            variant="outline"
            :loading="activeTab === 'scheduled' ? scheduledLoading : runsLoading"
            @click="refreshCurrent"
          >
            <RefreshCcw class="size-4" />
            刷新
          </LoadingButton>
        </template>
      </PageHeader>
      <AppApiErrorAlert
        v-if="pageError"
        :error="pageError"
        @dismiss="dismissPageError"
      />

      <section
        v-if="activeTab === 'scheduled' && isAdmin"
        class="min-w-0 space-y-4"
      >
        <Card>
          <CardContent class="space-y-4">
            <div
              data-testid="scheduled-overview"
              class="grid grid-cols-2 gap-3 sm:grid-cols-4"
            >
              <div class="rounded-lg bg-muted/70 p-4">
                <p class="text-xs text-muted-foreground">
                  定时任务
                </p>
                <strong class="mt-1 block text-2xl font-semibold tracking-tight tabular-nums">{{ scheduledOverview.total }}</strong>
              </div>
              <div class="rounded-lg bg-muted/70 p-4">
                <p class="text-xs text-muted-foreground">
                  正常
                </p>
                <strong class="mt-1 block text-2xl font-semibold tracking-tight tabular-nums text-success">{{ scheduledOverview.ok }}</strong>
              </div>
              <div class="rounded-lg bg-muted/70 p-4">
                <p class="text-xs text-muted-foreground">
                  执行中
                </p>
                <strong class="mt-1 block text-2xl font-semibold tracking-tight tabular-nums">{{ scheduledOverview.running }}</strong>
              </div>
              <div class="rounded-lg bg-muted/70 p-4">
                <p class="text-xs text-muted-foreground">
                  异常 / 不可用
                </p>
                <strong class="mt-1 block text-2xl font-semibold tracking-tight tabular-nums text-destructive">{{ scheduledOverview.issue }}</strong>
              </div>
            </div>

            <div
              v-if="scheduledInitialLoading"
              class="space-y-2"
            >
              <Skeleton
                v-for="index in 4"
                :key="index"
                class="h-9 w-full"
              />
            </div>
            <Empty v-else-if="!scheduledItems.length">
              <EmptyHeader>
                <EmptyTitle>暂无定时任务</EmptyTitle>
                <EmptyDescription>当前没有可展示的周期任务定义。</EmptyDescription>
              </EmptyHeader>
            </Empty>
            <div
              v-else
              class="relative"
              :aria-busy="scheduledRefreshing || undefined"
            >
              <div
                v-if="scheduledRefreshing"
                class="pointer-events-none absolute inset-x-0 top-2 z-10 flex justify-center"
              >
                <div class="flex items-center gap-2 rounded-full border bg-background/95 px-3 py-1 text-xs text-muted-foreground shadow-sm">
                  <Loader2 class="size-3.5 animate-spin" />
                  加载中
                </div>
              </div>
              <Table
                data-testid="scheduled-table"
                :class="scheduledRefreshing ? 'opacity-70' : undefined"
              >
                <TableHeader>
                  <TableRow>
                    <SortableTableHeader
                      label="任务"
                      scope="tasks"
                      v-bind="scheduleTable.header('name')"
                    />
                    <SortableTableHeader
                      label="任务 ID"
                      scope="tasks"
                      v-bind="scheduleTable.header('jobId')"
                    />
                    <SortableTableHeader
                      class="w-[10rem]"
                      label="调度规则"
                      scope="tasks"
                      v-bind="scheduleTable.header('schedule')"
                    />
                    <SortableTableHeader
                      label="最近执行"
                      scope="tasks"
                      v-bind="scheduleTable.header('latestRun')"
                    />
                    <SortableTableHeader
                      label="下次执行"
                      scope="tasks"
                      v-bind="scheduleTable.header('nextRunTime')"
                    />
                  </TableRow>
                </TableHeader>
                <TableBody>
                  <TableRow
                    v-for="job in scheduleTable.sorted"
                    :key="job.jobId"
                    class="h-12 cursor-pointer"
                    @click="scheduledDetail = job"
                  >
                    <TableCell class="max-w-[16rem] truncate font-medium">
                      {{ job.name }}
                    </TableCell>
                    <TableCell class="max-w-[12rem] truncate font-mono text-xs text-muted-foreground">
                      {{ job.jobId }}
                    </TableCell>
                    <TableCell class="max-w-[10rem] truncate text-muted-foreground">
                      {{ job.schedule }}
                    </TableCell>
                    <TableCell>
                      <div
                        v-if="job.latestRun"
                        class="flex items-center gap-2"
                      >
                        <Badge :variant="runStatusVariant(job.latestRun.status)">
                          {{ runStatusLabel(job.latestRun.status) }}
                        </Badge>
                        <span class="truncate text-xs text-muted-foreground">
                          {{ lastRunTime(job) }}
                        </span>
                      </div>
                      <span
                        v-else
                        class="text-sm text-muted-foreground"
                      >暂无记录</span>
                    </TableCell>
                    <TableCell class="text-muted-foreground">
                      {{ formatDateTimeInDisplayTimezone(job.nextRunTime) }}
                    </TableCell>
                  </TableRow>
                </TableBody>
              </Table>
            </div>
          </CardContent>
        </Card>
      </section>

      <section
        v-else
        class="min-w-0 space-y-4"
      >
        <Card>
          <CardContent class="space-y-4">
            <div
              data-testid="runs-overview"
              class="grid grid-cols-2 gap-3 sm:grid-cols-4"
            >
              <div class="rounded-lg bg-muted/70 p-4">
                <p class="text-xs text-muted-foreground">
                  总记录
                </p>
                <strong class="mt-1 block text-2xl font-semibold tracking-tight tabular-nums">{{ runOverview.total }}</strong>
              </div>
              <div class="rounded-lg bg-muted/70 p-4">
                <p class="text-xs text-muted-foreground">
                  执行中
                </p>
                <strong class="mt-1 block text-2xl font-semibold tracking-tight tabular-nums">{{ runOverview.running }}</strong>
              </div>
              <div class="rounded-lg bg-muted/70 p-4">
                <p class="text-xs text-muted-foreground">
                  成功
                </p>
                <strong class="mt-1 block text-2xl font-semibold tracking-tight tabular-nums text-success">{{ runOverview.success }}</strong>
              </div>
              <div class="rounded-lg bg-muted/70 p-4">
                <p class="text-xs text-muted-foreground">
                  失败 / 部分失败
                </p>
                <strong class="mt-1 block text-2xl font-semibold tracking-tight tabular-nums text-destructive">{{ runOverview.failed }}</strong>
              </div>
            </div>

            <div
              data-testid="runs-filter"
              class="space-y-3 rounded-lg border bg-muted/20 p-3"
            >
              <div class="flex flex-wrap items-center gap-2">
                <div class="relative min-w-0 basis-full sm:flex-1 sm:basis-auto">
                  <Search class="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
                  <Input
                    v-model="filters.keyword"
                    class="pl-8"
                    placeholder="搜索任务名称、消息或任务 ID"
                    aria-label="搜索执行记录"
                    @keyup.enter="applyKeywordImmediately"
                    @update:model-value="scheduleKeywordApply"
                  />
                </div>
                <DropdownMenu>
                  <DropdownMenuTrigger as-child>
                    <Button
                      variant="outline"
                      size="sm"
                    >
                      <SlidersHorizontal class="size-4" />
                      状态：{{ selectedStatusesLabel }}
                    </Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent
                    align="start"
                    class="w-48"
                  >
                    <DropdownMenuLabel>状态</DropdownMenuLabel>
                    <DropdownMenuSeparator />
                    <DropdownMenuCheckboxItem
                      v-for="item in TASK_STATUS_OPTIONS"
                      :key="item.value"
                      :model-value="filters.statuses.includes(item.value)"
                      @update:model-value="(checked) => toggleStatus(item.value, Boolean(checked))"
                      @select.prevent
                    >
                      {{ item.label }}
                    </DropdownMenuCheckboxItem>
                  </DropdownMenuContent>
                </DropdownMenu>
                <Button
                  variant="outline"
                  size="sm"
                  @click="resetFilters"
                >
                  重置
                </Button>
              </div>
              <div class="grid gap-3 sm:grid-cols-3">
                <label class="grid min-w-0 gap-2 text-sm font-medium leading-none">
                  <span>任务类型</span>
                  <Input
                    v-model="filters.taskType"
                    class="h-10 w-full font-normal"
                    aria-label="任务类型"
                    placeholder="任务类型"
                    @keyup.enter="loadRuns(1)"
                    @blur="loadRuns(1)"
                  />
                </label>
                <AppDatePicker
                  v-model="filters.startedFrom"
                  class="w-full"
                  label="开始日期"
                  placeholder="开始日期"
                  @update:model-value="loadRuns(1)"
                />
                <AppDatePicker
                  v-model="filters.startedTo"
                  class="w-full"
                  label="结束日期"
                  placeholder="结束日期"
                  @update:model-value="loadRuns(1)"
                />
              </div>
            </div>

            <div
              v-if="runsInitialLoading"
              class="space-y-2"
            >
              <Skeleton
                v-for="index in 5"
                :key="index"
                class="h-9 w-full"
              />
            </div>
            <Empty v-else-if="!runs.length">
              <EmptyHeader>
                <EmptyTitle>暂无执行记录</EmptyTitle>
                <EmptyDescription>调整筛选条件后再试，或等待任务执行完成。</EmptyDescription>
              </EmptyHeader>
            </Empty>
            <template v-else>
              <div
                class="relative"
                :aria-busy="runsRefreshing || undefined"
              >
                <div
                  v-if="runsRefreshing"
                  class="pointer-events-none absolute inset-x-0 top-2 z-10 flex justify-center"
                >
                  <div class="flex items-center gap-2 rounded-full border bg-background/95 px-3 py-1 text-xs text-muted-foreground shadow-sm">
                    <Loader2 class="size-3.5 animate-spin" />
                    加载中
                  </div>
                </div>
                <Table :class="runsRefreshing ? 'opacity-70' : undefined">
                  <TableHeader>
                    <TableRow>
                      <TableHead>
                        <IndicatorHelpLabel
                          scope="tasks"
                          label="任务"
                          compact
                        />
                      </TableHead>
                      <TableHead>
                        <IndicatorHelpLabel
                          scope="tasks"
                          label="状态"
                          compact
                        />
                      </TableHead>
                      <TableHead>
                        <IndicatorHelpLabel
                          scope="tasks"
                          label="开始时间"
                          compact
                        />
                      </TableHead>
                      <TableHead>
                        <IndicatorHelpLabel
                          scope="tasks"
                          label="耗时"
                          compact
                        />
                      </TableHead>
                      <TableHead>
                        <IndicatorHelpLabel
                          scope="tasks"
                          label="结果摘要"
                          compact
                        />
                      </TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    <TableRow
                      v-for="run in runs"
                      :key="run.taskId"
                      class="h-12 cursor-pointer"
                      @click="openRunDetail(run)"
                    >
                      <TableCell class="max-w-[16rem] truncate font-medium">
                        {{ run.taskName || run.taskType }}
                      </TableCell>
                      <TableCell>
                        <Badge :variant="runStatusVariant(run.status)">
                          {{ runStatusLabel(run.status) }}
                        </Badge>
                      </TableCell>
                      <TableCell class="text-muted-foreground">
                        {{ runStartTime(run) }}
                      </TableCell>
                      <TableCell class="text-muted-foreground">
                        {{ formatDuration(run.durationSeconds) }}
                      </TableCell>
                      <TableCell class="max-w-[20rem] truncate text-muted-foreground">
                        {{ truncateText(run.message, 72) || '—' }}
                      </TableCell>
                    </TableRow>
                  </TableBody>
                </Table>
              </div>
              <AppPagination
                :current-page="runsPage"
                :total-pages="totalPages"
                class="pt-2"
                @page-change="loadRuns"
              />
            </template>
          </CardContent>
        </Card>
      </section>

      <ScheduledTaskDetailDialog
        :job="scheduledDetail"
        :running="runningJobId !== null"
        @update:open="(open) => { if (!open) closeScheduledDetail() }"
        @run="requestJobRun"
      />
      <TaskRunDetailDialog
        :open="detailOpen"
        :detail="detail"
        :loading="detailLoading"
        :error="detailError"
        :is-admin="isAdmin"
        @update:open="(open) => { if (!open) closeRunDetail() }"
        @dismiss-error="detailError = null"
      />
      <AppConfirmDialog
        :open="!!pendingJob"
        :title="confirmTitle"
        :description="confirmDescription"
        confirm-text="立即执行"
        :destructive="pendingSyncMode === 'full'"
        @confirm="confirmRunScheduled"
        @update:open="(open) => { if (!open) cancelConfirm() }"
      />
    </ModuleLayout>
  </div>
</template>
