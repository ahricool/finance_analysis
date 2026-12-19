<script setup lang="ts">
import type { AcceptableValue } from 'reka-ui';
import { computed, ref, watch } from 'vue';
import { storeToRefs } from 'pinia';
import { Bell, ChevronDown, LogOut, Monitor, Moon, Palette, Sun, User, UserRound } from 'lucide-vue-next';
import { RouterLink, RouterView, useRoute } from 'vue-router';
import MarketSwitch from './MarketSwitch.vue';
import AppConfirmDialog from '@/components/app/AppConfirmDialog.vue';
import { Avatar, AvatarFallback, AvatarImage } from '@/components/ui/avatar';
import { Button } from '@/components/ui/button';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet';

import { useAuth } from '@/composables/useAuth';
import { useCurrentTime } from '@/composables/useCurrentTime';
import { useTheme, type ThemePreference } from '@/composables/useTheme';
import { APP_NAME } from '@/config/app';
import { mainNavItems, profileNavItems, type MainNavItem, type NavDestination } from '@/config/mainNav';
import { useAuthStore } from '@/stores/authStore';
import { DISPLAY_TIMEZONES, useTimezoneStore } from '@/stores/timezoneStore';

const route = useRoute();
const authStore = useAuthStore();
const { currentUser } = storeToRefs(authStore);
const { logout } = useAuth();
const { theme, setTheme } = useTheme();
const timezoneStore = useTimezoneStore();
const { displayTimezone } = storeToRefs(timezoneStore);
const showLogoutConfirm = ref(false);
const mobileNavOpen = ref(false);
const now = useCurrentTime(1000);
const timezoneOptions = computed(() => DISPLAY_TIMEZONES.map((option) => ({
  ...option,
  currentTime: new Intl.DateTimeFormat('zh-CN', {
    timeZone: option.value,
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hourCycle: 'h23',
  }).format(now.value),
})));

const visibleMainNavItems = computed(() => mainNavItems.map((item) => ({
  ...item,
  children: item.children?.filter((child) => !child.adminOnly || currentUser.value?.role === 'admin'),
})));

const mobileMainNavItems = computed<MainNavItem[]>(() => [
  ...visibleMainNavItems.value,
  { key: 'profile', label: '个人中心', to: '/profile/info', icon: UserRound, children: profileNavItems },
]);

const THEME_OPTIONS: Array<{ value: ThemePreference; label: string; icon: typeof Monitor }> = [
  { value: 'system', label: '跟随系统', icon: Monitor },
  { value: 'light', label: '浅色', icon: Sun },
  { value: 'dark', label: '深色', icon: Moon },
];

const themeLabel = computed(
  () => THEME_OPTIONS.find((option) => option.value === theme.value)?.label ?? '跟随系统',
);

function isDestinationActive(item: NavDestination): boolean {
  if (item.exact) return route.path === item.to;
  if (item.activePathPrefix) return route.path.startsWith(item.activePathPrefix);
  return route.path === item.to || route.path.startsWith(`${item.to}/`);
}

function isNavItemActive(item: MainNavItem): boolean {
  return isDestinationActive(item) || (item.children?.some(isDestinationActive) ?? false);
}

function mainNavClass(item: MainNavItem) {
  return [
    'relative h-9 gap-1.5 px-2 transition-colors xl:px-3',
    isNavItemActive(item) && 'bg-muted/80 font-semibold text-foreground after:absolute after:inset-x-2 after:-bottom-2.5 after:h-0.5 after:rounded-full after:bg-brand',
  ];
}

const initials = computed(() =>
  (currentUser.value?.username || currentUser.value?.email || 'U').slice(0, 1).toUpperCase(),
);

function setThemePreference(value: AcceptableValue) {
  if (value === 'light' || value === 'dark' || value === 'system') {
    setTheme(value);
  }
}

function setTimezonePreference(value: AcceptableValue) {
  if (value === 'Asia/Shanghai' || value === 'America/New_York') {
    timezoneStore.setDisplayTimezone(value);
  }
}

async function onLogoutConfirm() {
  showLogoutConfirm.value = false;
  await logout();
}

watch(
  () => route.fullPath,
  () => {
    mobileNavOpen.value = false;
  },
);
</script>

<template>
  <div class="flex min-h-screen flex-col overflow-x-clip bg-background text-foreground">
    <header class="app-bar sticky top-0 z-40 border-b border-border/80 bg-background/95 text-foreground shadow-sm backdrop-blur-md supports-[backdrop-filter]:bg-background/80">
      <div
        class="mx-auto flex h-14 w-full max-w-[1500px] items-center gap-2 px-4 sm:px-6"
        data-testid="shell-header-content"
      >
        <button
          type="button"
          class="flex min-w-0 items-center gap-2 rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring lg:hidden"
          aria-label="打开导航菜单"
          aria-haspopup="dialog"
          :aria-expanded="mobileNavOpen"
          data-testid="mobile-nav-trigger"
          @click="mobileNavOpen = true"
        >
          <span class="flex size-8 shrink-0 items-center justify-center overflow-hidden rounded-lg bg-brand/15">
            <img
              src="/flower.svg"
              alt=""
              class="size-7"
            />
          </span>
          <span class="truncate text-[15px] font-semibold tracking-tight">{{ APP_NAME }}</span>
        </button>

        <RouterLink
          to="/dashboard"
          class="hidden min-w-0 items-center gap-2 rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring lg:flex"
          aria-label="回到动态"
        >
          <span class="flex size-8 shrink-0 items-center justify-center overflow-hidden rounded-lg bg-brand/15">
            <img
              src="/flower.svg"
              alt=""
              class="size-7"
            />
          </span>
          <span class="truncate text-[15px] font-semibold tracking-tight">{{ APP_NAME }}</span>
        </RouterLink>

        <nav
          class="hidden min-w-0 flex-1 items-center lg:ml-2 lg:flex xl:ml-6 xl:gap-1"
          aria-label="主导航"
          data-testid="desktop-main-nav"
        >
          <template
            v-for="item in visibleMainNavItems"
            :key="item.key"
          >
            <DropdownMenu
              v-if="item.children"
              :modal="false"
            >
              <DropdownMenuTrigger as-child>
                <Button
                  variant="ghost"
                  size="sm"
                  :aria-label="item.label"
                  :aria-current="isNavItemActive(item) ? 'page' : undefined"
                  :class="mainNavClass(item)"
                >
                  <component
                    :is="item.icon"
                    class="hidden min-[1152px]:block"
                  />{{ item.label }}<ChevronDown class="size-3.5 opacity-60" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent
                align="start"
                :side-offset="12"
                class="w-52"
              >
                <DropdownMenuItem
                  v-for="child in item.children"
                  :key="child.key"
                  as-child
                >
                  <RouterLink
                    :to="child.to"
                    :aria-current="isDestinationActive(child) ? 'page' : undefined"
                    :class="isDestinationActive(child) && 'bg-accent font-semibold'"
                  >
                    <component :is="child.icon" />{{ child.label }}
                  </RouterLink>
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
            <Button
              v-else
              as-child
              variant="ghost"
              size="sm"
            >
              <RouterLink
                :to="item.to"
                :aria-label="item.label"
                :aria-current="isNavItemActive(item) ? 'page' : undefined"
                :class="mainNavClass(item)"
              >
                <component
                  :is="item.icon"
                  class="hidden min-[1152px]:block"
                />{{ item.label }}
              </RouterLink>
            </Button>
          </template>
        </nav>

        <div class="ml-auto flex shrink-0 items-center gap-1">
          <MarketSwitch v-if="currentUser" />
          <DropdownMenu
            v-if="currentUser"
            :modal="false"
          >
            <DropdownMenuTrigger as-child>
              <Button
                variant="ghost"
                size="icon"
                aria-label="打开用户菜单"
                class="rounded-full"
              >
                <Avatar class="size-8 border border-border">
                  <AvatarImage
                    v-if="currentUser.avatarUrl"
                    :src="currentUser.avatarUrl"
                    alt=""
                  />
                  <AvatarFallback class="bg-brand/15 text-foreground">
                    <User class="size-4" /><span class="sr-only">{{ initials }}</span>
                  </AvatarFallback>
                </Avatar>
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent
              align="end"
              class="w-64"
            >
              <DropdownMenuLabel>
                <p class="truncate">
                  {{ currentUser.username }}
                </p>
                <p class="truncate font-normal text-muted-foreground">
                  {{ currentUser.email }}
                </p>
              </DropdownMenuLabel>
              <DropdownMenuSeparator />
              <DropdownMenuItem as-child>
                <RouterLink to="/profile/info">
                  <UserRound />个人中心
                </RouterLink>
              </DropdownMenuItem>
              <DropdownMenuItem as-child>
                <RouterLink
                  to="/notifications"
                  data-testid="notification-center-link"
                >
                  <Bell />消息中心
                </RouterLink>
              </DropdownMenuItem>
              <DropdownMenuSub>
                <DropdownMenuSubTrigger data-testid="theme-menu">
                  <Palette />主题
                  <span class="ml-auto truncate text-xs text-muted-foreground">{{ themeLabel }}</span>
                </DropdownMenuSubTrigger>
                <DropdownMenuSubContent class="w-44">
                  <DropdownMenuRadioGroup
                    :model-value="theme"
                    aria-label="主题"
                    data-testid="theme-preference"
                    @update:model-value="setThemePreference"
                  >
                    <DropdownMenuRadioItem
                      v-for="option in THEME_OPTIONS"
                      :key="option.value"
                      :value="option.value"
                    >
                      <component :is="option.icon" />{{ option.label }}
                    </DropdownMenuRadioItem>
                  </DropdownMenuRadioGroup>
                </DropdownMenuSubContent>
              </DropdownMenuSub>
              <DropdownMenuSeparator />
              <DropdownMenuLabel>时区</DropdownMenuLabel>
              <DropdownMenuRadioGroup
                :model-value="displayTimezone"
                aria-label="时区"
                data-testid="timezone-preference"
                @update:model-value="setTimezonePreference"
              >
                <DropdownMenuRadioItem
                  v-for="option in timezoneOptions"
                  :key="option.value"
                  :value="option.value"
                >
                  <span class="flex flex-col gap-0.5">
                    <span>{{ option.label }}</span>
                    <span class="text-xs tabular-nums text-muted-foreground">{{ option.currentTime }}</span>
                  </span>
                </DropdownMenuRadioItem>
              </DropdownMenuRadioGroup>
              <DropdownMenuSeparator />
              <DropdownMenuItem
                variant="destructive"
                @select="showLogoutConfirm = true"
              >
                <LogOut />退出登录
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>
    </header>

    <Sheet
      :open="mobileNavOpen"
      @update:open="mobileNavOpen = $event"
    >
      <SheetContent
        side="left"
        class="w-[min(20rem,85vw)] gap-0 p-0"
        data-testid="mobile-nav-sheet"
      >
        <SheetHeader class="h-14 shrink-0 justify-center border-b px-4 py-0 text-left">
          <SheetTitle class="flex min-w-0 items-center gap-2">
            <span class="flex size-8 shrink-0 items-center justify-center overflow-hidden rounded-lg bg-brand/15">
              <img
                src="/flower.svg"
                alt=""
                class="size-7"
              />
            </span>
            <span class="truncate text-[15px] font-semibold tracking-tight">{{ APP_NAME }}</span>
          </SheetTitle>
        </SheetHeader>
        <nav
          class="min-h-0 flex-1 overflow-y-auto p-3"
          aria-label="移动端主导航"
          data-testid="mobile-main-nav"
        >
          <ul>
            <li
              v-for="item in mobileMainNavItems"
              :key="item.key"
              class="border-t border-border py-2 first:border-t-0 first:pt-0 last:pb-0"
            >
              <template v-if="item.children">
                <p
                  :id="`mobile-nav-${item.key}`"
                  class="flex items-center gap-2 px-3 py-2 text-sm font-semibold"
                  :class="isNavItemActive(item) ? 'text-foreground' : 'text-muted-foreground'"
                >
                  <component
                    :is="item.icon"
                    class="size-4 shrink-0"
                  />{{ item.label }}
                </p>
                <ul
                  :aria-labelledby="`mobile-nav-${item.key}`"
                  class="ml-5 space-y-1 border-l border-border pl-2"
                >
                  <li
                    v-for="child in item.children"
                    :key="child.key"
                  >
                    <RouterLink
                      :to="child.to"
                      class="flex items-center gap-2 rounded-md px-3 py-2.5 text-sm transition-colors hover:bg-muted"
                      :class="isDestinationActive(child) && 'bg-muted font-semibold text-foreground'"
                      :aria-current="isDestinationActive(child) ? 'page' : undefined"
                    >
                      <component
                        :is="child.icon"
                        class="size-4 shrink-0"
                      />{{ child.label }}
                    </RouterLink>
                  </li>
                </ul>
              </template>
              <RouterLink
                v-else
                :to="item.to"
                class="flex items-center gap-2 rounded-md px-3 py-2.5 text-sm font-semibold transition-colors hover:bg-muted"
                :class="isNavItemActive(item) && 'bg-muted text-foreground'"
                :aria-current="isNavItemActive(item) ? 'page' : undefined"
              >
                <component
                  :is="item.icon"
                  class="size-4 shrink-0"
                />{{ item.label }}
              </RouterLink>
            </li>
          </ul>
        </nav>
      </SheetContent>
    </Sheet>

    <!-- Leave symmetric gutters for the floating module sidebar on desktop. -->
    <main class="mx-auto w-full max-w-[1500px] min-w-0 flex-1 px-4 pb-10 pt-1 sm:px-6 lg:has-[.module-layout]:w-[calc(100%-6rem)]">
      <RouterView v-slot="{ Component, route: activeRoute }">
        <Transition
          name="page"
          mode="out-in"
        >
          <component
            :is="Component"
            :key="activeRoute.path"
          />
        </Transition>
      </RouterView>
    </main>

    <AppConfirmDialog
      :open="showLogoutConfirm"
      title="退出登录"
      description="确认退出当前登录状态吗？退出后需要重新输入密码。"
      confirm-text="确认退出"
      destructive
      @confirm="onLogoutConfirm"
      @update:open="showLogoutConfirm = $event"
    />
  </div>
</template>

<style scoped>
/* Keep the original neutral navigation palette local to the header. */
.app-bar {
  --background: 0 0% 100%;
  --foreground: 0 0% 3.9%;
  --muted: 0 0% 96.1%;
  --muted-foreground: 0 0% 45.1%;
  --border: 0 0% 89.8%;
  --input: var(--border);
  --brand: 342 64% 68%;
  --ring: var(--brand);
}

.dark .app-bar {
  --background: 0 0% 3.9%;
  --foreground: 0 0% 98%;
  --muted: 0 0% 14.9%;
  --muted-foreground: 0 0% 63.9%;
  --border: 0 0% 18%;
  --brand: 342 70% 72%;
}
</style>
