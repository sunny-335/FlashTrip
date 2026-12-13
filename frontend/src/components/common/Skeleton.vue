<script setup lang="ts">
/** 骨架屏占位：先渲染占位块、数据到位后替换，避免首屏空白等待。
 *  - shape=line：文字行（可指定 rows，最后一行更短）
 *  - shape=rect：卡片 / 封面块
 *  - shape=circle：头像 / 图标圆块
 *  动画由全局 .skeleton 类提供（含 prefers-reduced-motion 降级）。
 *  注意：不在 props 中声明 class / style——它们由 Vue 自动透传到根元素。
 */
withDefaults(
  defineProps<{
    shape?: 'line' | 'rect' | 'circle'
    rows?: number
    width?: string
    height?: string
    rounded?: string
  }>(),
  { shape: 'line', rows: 1, width: '', height: '', rounded: '' },
)
</script>

<template>
  <!-- 多行文本骨架：最后一行缩短，更像真实段落 -->
  <div v-if="shape === 'line' && rows > 1" class="space-y-2" aria-hidden="true">
    <div
      v-for="i in rows"
      :key="i"
      class="skeleton h-3.5"
      :style="{ width: i === rows ? '60%' : (width || '100%'), borderRadius: rounded || '0.375rem' }"
    ></div>
  </div>

  <!-- 单行文本骨架 -->
  <div
    v-else-if="shape === 'line'"
    class="skeleton h-3.5"
    :style="{ width: width || '100%', borderRadius: rounded || '0.375rem' }"
    aria-hidden="true"
  ></div>

  <!-- 圆形骨架（头像 / 图标） -->
  <div
    v-else-if="shape === 'circle'"
    class="skeleton"
    :style="{ width: width || '2.5rem', height: height || width || '2.5rem', borderRadius: '9999px' }"
    aria-hidden="true"
  ></div>

  <!-- 矩形块骨架（卡片 / 封面 / 按钮） -->
  <div
    v-else
    class="skeleton"
    :style="{ width: width || '100%', height: height || '6rem', borderRadius: rounded || '0.75rem' }"
    aria-hidden="true"
  ></div>
</template>
