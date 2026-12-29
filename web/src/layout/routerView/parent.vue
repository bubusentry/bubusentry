<template>
	<div class="layout-parent">
		<router-view v-slot="{ Component, route: currentRoute }">
			<transition :name="setTransitionName" mode="out-in">
				<keep-alive :include="getKeepAliveNames" v-if="showView">
					<component
						:is="wrapKeepAlive(Component, currentRoute)"
						:key="getComponentKey(currentRoute)"
						class="w100"
						v-show="!isIframePage"
					/>
				</keep-alive>
			</transition>
		</router-view>
		<transition :name="setTransitionName" mode="out-in">
			<Iframes class="w100" v-show="isIframePage" :refreshKey="state.iframeRefreshKey" :name="setTransitionName"
				:list="state.iframeList" />
		</transition>
	</div>
</template>

<script setup lang="ts" name="layoutParentView">
import { defineAsyncComponent, defineComponent, h, computed, reactive, onBeforeMount, onUnmounted, nextTick, watch, onMounted, ref, provide } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { storeToRefs } from 'pinia';
import { useKeepALiveNames } from '/@/stores/keepAliveNames';
import { useThemeConfig } from '/@/stores/themeConfig';
import { Session } from '/@/utils/storage';
import mittBus from '/@/utils/mitt';

// 引入组件
const Iframes = defineAsyncComponent(() => import('/@/layout/routerView/iframes.vue'));

// 定义变量内容
const route = useRoute();
const router = useRouter();
const storesKeepAliveNames = useKeepALiveNames();
const storesThemeConfig = useThemeConfig();
const { keepAliveNames, cachedViews } = storeToRefs(storesKeepAliveNames);
const { themeConfig } = storeToRefs(storesThemeConfig);
const state = reactive<ParentViewState>({
	refreshRouterViewKey: '', // 非 iframe tagsview 右键菜单刷新时
	iframeRefreshKey: '', // iframe tagsview 右键菜单刷新时
	keepAliveNameList: [],
	iframeList: [],
});

//全局依赖刷新页面
const showView = ref(true)
/**
 * 刷新页面
 */
const refreshView = function () {
	showView.value = false // 通过v-if移除router-view节点
	nextTick(() => {
		showView.value = true // DOM更新后再通过v-if添加router-view节点
	})
}
provide('refreshView', refreshView)

// 设置主界面切换动画
const setTransitionName = computed(() => {
	return themeConfig.value.animation;
});
// 获取组件缓存列表(name值)
const getKeepAliveNames = computed(() => {
	return themeConfig.value.isTagsview ? cachedViews.value : state.keepAliveNameList;
});

// 为每个路由组件生成与 route.name 对齐的 KeepAlive 包装名，确保任意页面（含 <script setup> 无显式 name 的页面）都能完整保留 Tab/翻页/筛选状态
const wrapperMap = new Map<string, any>();
const refreshCounters = reactive<Record<string, number>>({});

const wrapKeepAlive = (component: any, currentRoute: any) => {
	if (!component) return component;
	const routeName = String(currentRoute?.name || currentRoute?.path || '');
	if (!routeName) return component;
	let wrapper = wrapperMap.get(routeName);
	if (!wrapper) {
		wrapper = defineComponent({
			name: routeName,
			render() {
				return h(component);
			},
		});
		wrapperMap.set(routeName, wrapper);
	}
	return wrapper;
};

const getComponentKey = (currentRoute: any) => {
	const base = decodeURI(currentRoute?.path || route.path);
	const ver = refreshCounters[base] || 0;
	return ver ? `${base}#r${ver}` : base;
};
// 设置 iframe 显示/隐藏
const isIframePage = computed(() => {
	return route.meta.isIframe;
});
// 获取 iframe 组件列表(未进行渲染)
const getIframeListRoutes = async () => {
	router.getRoutes().forEach((v) => {
		if (v.meta.isIframe) {
			v.meta.isIframeOpen = false;
			v.meta.loading = true;
			state.iframeList.push({ ...v });
		}
	});
};
// 页面加载前，处理缓存，页面刷新时路由缓存处理
onBeforeMount(() => {
	state.keepAliveNameList = keepAliveNames.value;
	mittBus.on('onTagsViewRefreshRouterView', (fullPath: string) => {
		const pathOnly = decodeURI((fullPath || route.path).split('?')[0]);
		const curName = String(route.name || '');
		state.keepAliveNameList = keepAliveNames.value.filter((name: string) => curName !== name);
		state.iframeRefreshKey = '';
		refreshCounters[pathOnly] = (refreshCounters[pathOnly] || 0) + 1;
		nextTick(() => {
			state.refreshRouterViewKey = pathOnly;
			state.iframeRefreshKey = fullPath;
			state.keepAliveNameList = keepAliveNames.value;
		});
	});
});
// 页面加载时
onMounted(() => {
	getIframeListRoutes();
	// https://gitee.com/lyt-top/vue-next-admin/issues/I58U75
	// https://gitee.com/lyt-top/vue-next-admin/issues/I59RXK
	// https://gitee.com/lyt-top/vue-next-admin/pulls/40
	nextTick(() => {
		setTimeout(() => {
			if (themeConfig.value.isCacheTagsView) {
				let tagsViewArr: RouteItem[] = Session.get('tagsViewList') || [];
				const names = tagsViewArr
					.filter((item) => item?.name && !item.meta?.isIframe)
					.map((item) => String(item.name));
				const cur = String(route.name || '');
				if (cur && !route.meta?.isIframe && !names.includes(cur)) {
					names.push(cur);
				}
				cachedViews.value = Array.from(new Set(names));
			}
		}, 0);
	});
});
// 页面卸载时
onUnmounted(() => {
	mittBus.off('onTagsViewRefreshRouterView', () => { });
});
// 监听路由变化：保持按 path 稳定复用缓存实例，同时确保当前页签进入 cachedViews
watch(
	() => route.path,
	() => {
		state.refreshRouterViewKey = decodeURI(route.path);
		if (route.name && !route.meta?.isIframe) {
			storesKeepAliveNames.addCachedView(route);
		}
	},
	{
		immediate: true,
	}
);
</script>
