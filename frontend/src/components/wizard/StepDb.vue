<script setup lang="ts">
/**
 * 第 1 步：数据库与缓存。
 * - 数据库固定为 SQLite 单文件（数据目录下），零配置、无需填写任何连接信息；
 * - Redis 可选，只填写一个连接串：redis://[username][:password@]host[:port][/db]。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { CheckCircle2, Database, Server } from 'lucide-vue-next'
import { ApiError } from '@/lib/api'
import Button from '@/components/ui/Button.vue'
import Input from '@/components/ui/Input.vue'
import Badge from '@/components/ui/Badge.vue'
import { useConfigStore, type InstallIn, type WizardProbe } from '@/stores/config'

const props = defineProps<{ form: InstallIn; probe: WizardProbe }>()
const cfg = useConfigStore()
const testing = ref(false)
const redisTesting = ref(false)

const redisReady = computed(() => props.form.redis_url.trim().length > 0)

watch(() => props.form.redis_url, () => {
  props.probe.redis.ok = false
  props.probe.redis.tested = false
  props.probe.redis.error = ''
})

async function test() {
  testing.value = true
  props.probe.db.error = ''
  props.probe.db.tested = true
  try {
    const r = await cfg.testDb({})
    props.probe.db.ok = r.ok
    props.probe.db.dialect = r.dialect
    props.probe.db.version = r.version
    if (!r.ok) props.probe.db.error = '连接未通过'
  } catch (e) {
    props.probe.db.ok = false
    props.probe.db.error = e instanceof ApiError ? e.message : (e as Error).message
  } finally {
    testing.value = false
  }
}

async function testRedis() {
  redisTesting.value = true
  props.probe.redis.error = ''
  props.probe.redis.tested = true
  try {
    const r = await cfg.testRedis({ url: props.form.redis_url.trim() })
    props.probe.redis.ok = r.ok
    props.probe.redis.enabled = r.enabled
    props.form.redis_enabled = r.enabled
  } catch (e) {
    props.probe.redis.ok = false
    props.probe.redis.error = e instanceof ApiError ? e.message : (e as Error).message
  } finally {
    redisTesting.value = false
  }
}

onMounted(() => {
  if (!props.probe.db.tested) void test()
})
</script>

<template>
  <div class="space-y-5">
    <div class="flex items-start gap-2 rounded-lg border border-border bg-muted/50 p-3 text-xs leading-relaxed text-muted-foreground">
      <Database class="mt-0.5 h-4 w-4 shrink-0" />
      <span>数据库固定使用 SQLite 单文件，保存在数据卷内，无需填写任何连接信息；镜像不捆绑数据库。Redis 为可选缓存 / 事件总线，只填一个连接串。</span>
    </div>

    <div class="rounded-lg border border-border bg-card p-3 text-xs leading-relaxed text-muted-foreground">
      SQLite 数据库文件位于数据目录：
      <span class="mt-1 block break-all font-mono text-[11px] text-foreground">/data/flashtrip.db</span>
    </div>

    <div class="flex items-center gap-2">
      <Button variant="outline" size="sm" :disabled="testing" @click="test">
        {{ testing ? '测试中…' : '测试 SQLite 连接' }}
      </Button>
      <span v-if="probe.db.ok" class="inline-flex items-center gap-1 text-xs text-primary">
        <CheckCircle2 class="h-3.5 w-3.5" /> 连接成功
        <Badge variant="outline">{{ probe.db.dialect }}</Badge>
      </span>
    </div>

    <div v-if="probe.db.ok && probe.db.version" class="rounded-lg border border-border bg-card p-3 text-xs text-muted-foreground">
      SQLite 版本：<span class="font-mono text-foreground">{{ probe.db.version }}</span>
    </div>
    <div v-if="probe.db.error" class="rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-xs text-destructive">
      {{ probe.db.error }}
    </div>

    <!-- Redis：单个连接串 -->
    <div class="border-t border-border pt-4">
      <div class="mb-3 flex items-start gap-2">
        <Server class="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" />
        <div>
          <p class="text-xs font-medium">Redis（可选）</p>
          <p class="mt-0.5 text-[11px] text-muted-foreground">
            留空则不启用，改用进程内事件总线。填写完整连接串后点「测试 Redis」。
          </p>
        </div>
      </div>
      <div class="space-y-1.5">
        <label class="text-xs font-medium">Redis 连接串</label>
        <Input
          v-model="form.redis_url"
          placeholder="redis://127.0.0.1:6379/0"
          autocomplete="off"
          spellcheck="false"
          class="font-mono"
        />
        <p class="text-[11px] leading-relaxed text-muted-foreground">
          格式 <span class="font-mono">redis://[username][:password@]host[:port][/db]</span>；
          有密码且无用户名时写成 <span class="font-mono">redis://:密码@主机:6379/0</span>。
        </p>
      </div>
      <div class="mt-3 flex items-center gap-2">
        <Button variant="outline" size="sm" :disabled="redisTesting || !redisReady" @click="testRedis">
          {{ redisTesting ? '测试中…' : '测试 Redis' }}
        </Button>
        <span v-if="probe.redis.ok" class="inline-flex items-center gap-1 text-xs text-primary">
          <CheckCircle2 class="h-3.5 w-3.5" /> 连接成功
        </span>
      </div>
      <p v-if="probe.redis.error" class="mt-2 text-xs text-destructive">{{ probe.redis.error }}</p>
    </div>
  </div>
</template>
