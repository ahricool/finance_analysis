<script setup lang="ts">
import {
  authApi,
  type UserGender,
  type UserProfileResponse,
} from '@/api/auth';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import { Button } from '@/components/ui/button';
import LoadingButton from '@/components/app/LoadingButton.vue';
import FieldInput from '@/components/forms/FieldInput.vue';
import FieldSelect from '@/components/forms/FieldSelect.vue';
import ModuleLayout from '@/components/layout/ModuleLayout.vue';
import AvatarCropper from '@/components/profile/AvatarCropper.vue';
import ChangePasswordCard from '@/components/settings/ChangePasswordCard.vue';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Separator } from '@/components/ui/separator';
import { Skeleton } from '@/components/ui/skeleton';
import { profileNavItems } from '@/config/mainNav';
import { useAuthStore } from '@/stores/authStore';
import { Camera, Save, Upload } from 'lucide-vue-next';
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue';
import { useRoute } from 'vue-router';

type ProfileTab = 'info' | 'password' | 'notification';

const authStore = useAuthStore();
const route = useRoute();
const profile = ref<UserProfileResponse | null>(null);
const isLoading = ref(false);
const pageError = ref<ParsedApiError | null>(null);
const infoError = ref<string | null>(null);
const infoSuccess = ref(false);
const avatarError = ref<string | null>(null);
const avatarSourceUrl = ref<string | null>(null);
const isSavingInfo = ref(false);
const isUploadingAvatar = ref(false);
const fileInput = ref<HTMLInputElement | null>(null);

const infoForm = reactive({
  username: '',
  gender: 'unknown' as UserGender,
});

const genderOptions: Array<{ value: UserGender; label: string }> = [
  { value: 'unknown', label: '未知' },
  { value: 'male', label: '男' },
  { value: 'female', label: '女' },
];

const avatarUrl = computed(
  () => profile.value?.avatarUrl || authStore.currentUser?.avatarUrl || '',
);
const activeTab = computed<ProfileTab>(() => {
  if (route.name === 'profile-password') return 'password';
  if (route.name === 'profile-notification') return 'notification';
  return 'info';
});

function applyProfile(nextProfile: UserProfileResponse) {
  profile.value = nextProfile;
  infoForm.username = nextProfile.username;
  infoForm.gender = nextProfile.extra.gender;
}

async function loadProfile() {
  isLoading.value = true;
  pageError.value = null;
  try {
    applyProfile(await authApi.getProfile());
  } catch (err) {
    pageError.value = getParsedApiError(err);
  } finally {
    isLoading.value = false;
  }
}

function clearAvatarSource() {
  if (avatarSourceUrl.value) {
    URL.revokeObjectURL(avatarSourceUrl.value);
    avatarSourceUrl.value = null;
  }
}

function chooseAvatar() {
  avatarError.value = null;
  fileInput.value?.click();
}

function onAvatarFileChange(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = '';
  if (!file) return;

  avatarError.value = null;
  if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) {
    avatarError.value = '请选择 JPEG、PNG 或 WebP 图片';
    return;
  }
  if (file.size > 5 * 1024 * 1024) {
    avatarError.value = '头像不能超过 5MB';
    return;
  }

  clearAvatarSource();
  avatarSourceUrl.value = URL.createObjectURL(file);
}

async function uploadCroppedAvatar(file: File) {
  avatarError.value = null;
  isUploadingAvatar.value = true;
  try {
    await authApi.uploadAvatar(file);
    await authStore.refreshStatus();
    clearAvatarSource();
    await loadProfile();
  } catch (err) {
    avatarError.value = getParsedApiError(err).message;
  } finally {
    isUploadingAvatar.value = false;
  }
}

async function saveInfo() {
  infoError.value = null;
  infoSuccess.value = false;
  if (!infoForm.username.trim()) {
    infoError.value = '请输入昵称';
    return;
  }

  isSavingInfo.value = true;
  try {
    applyProfile(
      await authApi.updateProfile({
        username: infoForm.username.trim(),
        gender: infoForm.gender,
      }),
    );
    await authStore.refreshStatus();
    infoSuccess.value = true;
  } catch (err) {
    infoError.value = getParsedApiError(err).message;
  } finally {
    isSavingInfo.value = false;
  }
}

onMounted(() => {
  void loadProfile();
});
onBeforeUnmount(clearAvatarSource);
</script>

<template>
  <div class="page-shell">
    <Alert
      v-if="pageError"
      variant="destructive"
    >
      <AlertTitle>加载失败</AlertTitle>
      <AlertDescription>{{ pageError.message }}</AlertDescription>
    </Alert>

    <ModuleLayout
      :items="profileNavItems"
      :active-key="activeTab"
      label="个人中心设置导航"
    >
      <section class="min-w-0">
        <Card v-if="activeTab === 'info'">
          <CardHeader>
            <CardTitle>我的信息</CardTitle>
          </CardHeader>
          <CardContent>
            <div
              v-if="isLoading"
              class="space-y-4"
            >
              <div class="flex items-center gap-4">
                <Skeleton class="size-24 rounded-full" /><div class="space-y-2">
                  <Skeleton class="h-5 w-36" /><Skeleton class="h-4 w-52" />
                </div>
              </div>
              <Skeleton class="h-10 w-full max-w-sm" />
              <Skeleton class="h-10 w-full max-w-xs" />
            </div>
            <div
              v-else
              class="space-y-5"
            >
              <div class="flex flex-col gap-4 sm:flex-row sm:items-center">
                <div
                  class="flex h-24 w-24 shrink-0 items-center justify-center overflow-hidden rounded-full border bg-muted text-muted-foreground"
                >
                  <img
                    v-if="avatarUrl"
                    :src="avatarUrl"
                    alt=""
                    class="h-full w-full object-cover"
                  />
                  <Camera
                    v-else
                    class="h-8 w-8"
                  />
                </div>
                <div class="min-w-0 flex-1 space-y-3">
                  <input
                    ref="fileInput"
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    class="hidden"
                    @change="onAvatarFileChange"
                  />
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    @click="chooseAvatar"
                  >
                    <Upload class="h-4 w-4" />
                    上传头像
                  </Button>
                  <Alert
                    v-if="avatarError"
                    variant="destructive"
                  >
                    <AlertTitle>头像保存失败</AlertTitle>
                    <AlertDescription>{{ avatarError }}</AlertDescription>
                  </Alert>
                </div>
              </div>

              <AvatarCropper
                v-if="avatarSourceUrl"
                :source-url="avatarSourceUrl"
                :is-submitting="isUploadingAvatar"
                @update:open="clearAvatarSource"
                @error="avatarError = $event"
                @cropped="uploadCroppedAvatar"
              />

              <Separator />

              <form
                class="space-y-4"
                @submit.prevent="saveInfo"
              >
                <FieldInput
                  id="profile-email"
                  label="邮箱"
                  class="max-w-sm"
                  :model-value="profile?.email ?? ''"
                  disabled
                  autocomplete="email"
                />
                <FieldInput
                  id="profile-username"
                  v-model="infoForm.username"
                  label="昵称"
                  class="max-w-xs"
                  placeholder="输入昵称"
                  :disabled="isSavingInfo"
                  autocomplete="nickname"
                />
                <FieldSelect
                  id="profile-gender"
                  label="性别"
                  class="max-w-xs"
                  :model-value="infoForm.gender"
                  :options="genderOptions"
                  :disabled="isSavingInfo"
                  @update:model-value="infoForm.gender = ($event || 'unknown') as UserGender"
                />

                <div>
                  <LoadingButton
                    type="submit"
                    variant="default"
                    :loading="isSavingInfo"
                  >
                    <Save class="h-4 w-4" />
                    保存信息
                  </LoadingButton>
                </div>
              </form>

              <Alert
                v-if="infoError"
                variant="destructive"
              >
                <AlertTitle>保存失败</AlertTitle>
                <AlertDescription>{{ infoError }}</AlertDescription>
              </Alert>
              <Alert
                v-if="infoSuccess"
                variant="success"
              >
                <AlertTitle>保存成功</AlertTitle>
                <AlertDescription>个人信息已更新。</AlertDescription>
              </Alert>
            </div>
          </CardContent>
        </Card>

        <ChangePasswordCard v-else-if="activeTab === 'password'" />

        <Card v-else>
          <CardHeader>
            <CardTitle>消息通知</CardTitle>
          </CardHeader>
          <CardContent>
            <p>系统通过 Telegram 群组按话题推送。持仓复盘发送到「市场研究」，成交提醒发送到「策略成交」。</p>
          </CardContent>
        </Card>
      </section>
    </ModuleLayout>
  </div>
</template>
