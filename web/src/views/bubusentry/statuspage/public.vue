<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import {
	publicStatusApi,
	type ComponentStatus,
	type NoticeStatus,
	type PublicStatusPayload,
} from '/@/api/bubusentry/statuspage';
import { formatMinuteDateTime } from '/@/utils/bubusentryFormat';
import { resolvedIsDark, currentLocale } from '/@/utils/appearance';
import AppearanceLocaleControls from '/@/components/bubusentry/AppearanceLocaleControls.vue';

const DEFAULT_GROUP_KEY = '__default_group__';

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const slug = computed(() => String(route.params.slug || ''));

const loading = ref(true);
const pageData = ref<PublicStatusPayload | null>(null);
const errorState = ref<{
	kind: 'none' | 'password' | 'auth' | 'not_found' | 'network_error';
	customTitle?: string;
	customSubtitle?: string;
	serverDetail?: string;
}>({ kind: 'none' });

const passwordInput = ref('');
const unlocking = ref(false);
const subscribeDialogVisible = ref(false);
const subscribing = ref(false);
const subForm = reactive({
	channel_type: 'email' as 'email' | 'webhook',
	target: '',
});

function tokenStorageKey(s: string) {
	return `bubusentry_status_unlock_${s}`;
}

const barColorMap: Record<ComponentStatus, string> = {
	operational: '#10b981',
	maintenance: '#3b82f6',
	degraded: '#f59e0b',
	partial_outage: '#f97316',
	major_outage: '#ef4444',
};

const bannerStyle = computed(() => {
	const st = pageData.value?.overall.status || 'operational';
	if (resolvedIsDark.value) {
		const darkMap: Record<ComponentStatus, { bg: string; border: string; text: string; dot: string }> = {
			operational: { bg: 'rgba(16, 185, 129, 0.14)', border: 'rgba(16, 185, 129, 0.35)', text: '#6ee7b7', dot: '#10b981' },
			maintenance: { bg: 'rgba(59, 130, 246, 0.14)', border: 'rgba(59, 130, 246, 0.35)', text: '#93c5fd', dot: '#3b82f6' },
			degraded: { bg: 'rgba(245, 158, 11, 0.14)', border: 'rgba(245, 158, 11, 0.35)', text: '#fcd34d', dot: '#f59e0b' },
			partial_outage: { bg: 'rgba(249, 115, 22, 0.14)', border: 'rgba(249, 115, 22, 0.35)', text: '#fdba74', dot: '#f97316' },
			major_outage: { bg: 'rgba(239, 68, 68, 0.14)', border: 'rgba(239, 68, 68, 0.35)', text: '#fca5a5', dot: '#ef4444' },
		};
		return darkMap[st] || darkMap.operational;
	}
	const map: Record<ComponentStatus, { bg: string; border: string; text: string; dot: string }> = {
		operational: { bg: '#ecfdf5', border: '#a7f3d0', text: '#065f46', dot: '#10b981' },
		maintenance: { bg: '#eff6ff', border: '#bfdbfe', text: '#1e40af', dot: '#3b82f6' },
		degraded: { bg: '#fffbeb', border: '#fde68a', text: '#92400e', dot: '#f59e0b' },
		partial_outage: { bg: '#fff7ed', border: '#fed7aa', text: '#9a3412', dot: '#f97316' },
		major_outage: { bg: '#fef2f2', border: '#fecaca', text: '#991b1b', dot: '#ef4444' },
	};
	return map[st] || map.operational;
});

const renderedGate = computed(() => {
	const st = errorState.value;
	if (st.kind === 'password') {
		return {
			title: st.customTitle || t('message.bubu.statusPage.gateProtectedTitle'),
			subtitle: st.customSubtitle || '',
			hint: t('message.bubu.statusPage.gateProtectedHint'),
		};
	}
	if (st.kind === 'auth') {
		return {
			title: st.customTitle || t('message.bubu.statusPage.gateAuthTitle'),
			subtitle: st.customSubtitle || '',
			hint: t('message.bubu.statusPage.gateAuthHint'),
		};
	}
	if (st.kind === 'not_found') {
		return {
			title: t('message.bubu.statusPage.gateNotFoundTitle'),
			subtitle: '',
			hint: t('message.bubu.statusPage.notFound'),
		};
	}
	if (st.kind === 'network_error') {
		return {
			title: t('message.bubu.statusPage.gateErrorTitle'),
			subtitle: '',
			hint: t('message.bubu.statusPage.gateErrorHint'),
		};
	}
	return { title: '', subtitle: '', hint: '' };
});

const overallLabel = computed(() => {
	const st = pageData.value?.overall.status;
	const map: Record<string, string> = {
		operational: t('message.bubu.statusPage.allOperational'),
		degraded: t('message.bubu.statusPage.degraded'),
		partial_outage: t('message.bubu.statusPage.partialOutage'),
		major_outage: t('message.bubu.statusPage.majorOutage'),
		maintenance: t('message.bubu.statusPage.maintenance'),
	};
	return (st && map[st]) || pageData.value?.overall.label || t('message.bubu.statusPage.allOperational');
});

function componentStatusText(status: ComponentStatus, fallback?: string): string {
	const map: Record<ComponentStatus, string> = {
		operational: t('message.bubu.statusPage.operational'),
		degraded: t('message.bubu.statusPage.degradedPerf'),
		partial_outage: t('message.bubu.statusPage.partialOutageShort'),
		major_outage: t('message.bubu.statusPage.majorOutageShort'),
		maintenance: t('message.bubu.statusPage.underMaintenance'),
	};
	return map[status] || fallback || status;
}

function noticeStatusText(status?: NoticeStatus | string, fallback?: string): string {
	const map: Record<NoticeStatus, string> = {
		investigating: t('message.bubu.statusPage.statusInvestigating'),
		identified: t('message.bubu.statusPage.statusIdentified'),
		monitoring: t('message.bubu.statusPage.statusMonitoring'),
		resolved: t('message.bubu.statusPage.statusResolved'),
		scheduled: t('message.bubu.statusPage.statusScheduled'),
	};
	if (status && status in map) {
		return map[status as NoticeStatus];
	}
	return fallback || String(status || '');
}

function buildComponentGroups(list: PublicStatusPayload['components'], defaultGroupLabel: string) {
	const groups = new Map<string, { groupKey: string; displayName: string; items: PublicStatusPayload['components'] }>();
	for (const c of list || []) {
		const rawName = (c.group_name || '').trim();
		const groupKey = rawName ? `named:${rawName}` : DEFAULT_GROUP_KEY;
		if (!groups.has(groupKey)) {
			groups.set(groupKey, {
				groupKey,
				displayName: rawName || defaultGroupLabel,
				items: [],
			});
		}
		groups.get(groupKey)!.items.push(c);
	}
	return Array.from(groups.values());
}

const groupedComponents = computed(() =>
	buildComponentGroups(pageData.value?.components || [], t('message.bubu.statusPage.defaultGroup'))
);

const fmtTime = (val?: string | null) => formatMinuteDateTime(val);

function syncDocumentTitle() {
	if (pageData.value?.title) {
		document.title = pageData.value.title;
	} else if (errorState.value.customTitle) {
		document.title = errorState.value.customTitle;
	} else {
		document.title = t('message.bubu.statusPage.defaultTitle');
	}
}

async function loadStatusPage() {
	if (!slug.value) return;
	loading.value = true;
	errorState.value = { kind: 'none' };
	try {
		const savedTok = sessionStorage.getItem(tokenStorageKey(slug.value)) || '';
		const data = await publicStatusApi.fetch(slug.value, savedTok);
		pageData.value = data;
		syncDocumentTitle();
	} catch (err: any) {
		const status = err?.response?.status;
		const body = err?.response?.data || {};
		pageData.value = null;
		if (status === 401 && body.requires_password) {
			errorState.value = {
				kind: 'password',
				customTitle: body.title || '',
				customSubtitle: body.subtitle || '',
				serverDetail: body.detail || '',
			};
		} else if (status === 401 && body.requires_auth) {
			errorState.value = {
				kind: 'auth',
				customTitle: body.title || '',
				customSubtitle: body.subtitle || '',
				serverDetail: body.detail || '',
			};
		} else if (status === 404 || status === 410) {
			errorState.value = {
				kind: 'not_found',
				serverDetail: body.detail || '',
			};
		} else {
			errorState.value = {
				kind: 'network_error',
				serverDetail: body.detail || '',
			};
		}
		syncDocumentTitle();
	} finally {
		loading.value = false;
	}
}

async function handleUnlock() {
	if (!passwordInput.value.trim()) {
		ElMessage.warning(t('message.bubu.statusPage.enterPasswordPrompt'));
		return;
	}
	unlocking.value = true;
	try {
		const res = await publicStatusApi.unlock(slug.value, passwordInput.value.trim());
		if (res.ok && res.token) {
			sessionStorage.setItem(tokenStorageKey(slug.value), res.token);
			passwordInput.value = '';
			await loadStatusPage();
		}
	} catch (err: any) {
		ElMessage.error(err?.response?.data?.detail || t('message.bubu.statusPage.invalidPassword'));
	} finally {
		unlocking.value = false;
	}
}

function goLogin() {
	router.push(`/login?redirect=${encodeURIComponent(route.fullPath)}`);
}

async function handleSubscribe() {
	if (!subForm.target.trim()) {
		ElMessage.warning(t('message.bubu.statusPage.enterTargetPrompt'));
		return;
	}
	subscribing.value = true;
	try {
		const savedTok = sessionStorage.getItem(tokenStorageKey(slug.value)) || '';
		await publicStatusApi.subscribe(
			slug.value,
			{ channel_type: subForm.channel_type, target: subForm.target.trim() },
			savedTok
		);
		ElMessage.success(t('message.bubu.statusPage.subscribeSuccess'));
		subscribeDialogVisible.value = false;
		subForm.target = '';
	} catch (err: any) {
		ElMessage.error(err?.response?.data?.detail || t('message.bubu.statusPage.subscribeFailed'));
	} finally {
		subscribing.value = false;
	}
}

watch(slug, () => loadStatusPage());
watch(currentLocale, () => syncDocumentTitle());
onMounted(() => loadStatusPage());
</script>

<template>
	<div class="sp-shell" v-loading="loading">
		<!-- Top-right controls on gated/error views -->
		<div v-if="!loading && errorState.kind !== 'none'" class="sp-gate-controls">
			<AppearanceLocaleControls :show-fullscreen="false" />
		</div>

		<!-- Gate: Password Protected -->
		<div v-if="!loading && errorState.kind === 'password'" class="gate-card">
			<div class="gate-icon">🔒</div>
			<h2 class="gate-title">{{ renderedGate.title }}</h2>
			<p v-if="renderedGate.subtitle" class="gate-sub">{{ renderedGate.subtitle }}</p>
			<p class="gate-hint">{{ renderedGate.hint }}</p>
			<div class="gate-form">
				<el-input
					v-model="passwordInput"
					type="password"
					show-password
					:placeholder="t('message.bubu.statusPage.passwordPlaceholder')"
					size="large"
					@keyup.enter="handleUnlock"
				/>
				<el-button type="primary" size="large" :loading="unlocking" style="width: 100%" @click="handleUnlock">
					{{ t('message.bubu.statusPage.unlockBtn') }}
				</el-button>
			</div>
		</div>

		<!-- Gate: Internal Authenticated Only -->
		<div v-else-if="!loading && errorState.kind === 'auth'" class="gate-card">
			<div class="gate-icon">🛡️</div>
			<h2 class="gate-title">{{ renderedGate.title }}</h2>
			<p v-if="renderedGate.subtitle" class="gate-sub">{{ renderedGate.subtitle }}</p>
			<p class="gate-hint">{{ renderedGate.hint }}</p>
			<el-button type="primary" size="large" @click="goLogin">
				{{ t('message.bubu.statusPage.signInBtn') }}
			</el-button>
		</div>

		<!-- Gate: Not Found -->
		<div v-else-if="!loading && errorState.kind === 'not_found'" class="gate-card">
			<div class="gate-icon">🌐</div>
			<h2 class="gate-title">{{ renderedGate.title }}</h2>
			<p class="gate-hint">{{ renderedGate.hint }}</p>
		</div>

		<!-- Gate: Temporary Network / Server Error -->
		<div v-else-if="!loading && errorState.kind === 'network_error'" class="gate-card">
			<div class="gate-icon">⚠️</div>
			<h2 class="gate-title">{{ renderedGate.title }}</h2>
			<p class="gate-hint">{{ renderedGate.hint }}</p>
			<el-button type="primary" size="large" @click="loadStatusPage">
				{{ t('message.bubu.statusPage.retryBtn') }}
			</el-button>
		</div>

		<!-- Main Public Status Page -->
		<div v-else-if="pageData" class="sp-container">
			<header class="sp-header">
				<div class="sp-brand">
					<img v-if="pageData.logo_url" :src="pageData.logo_url" alt="logo" class="sp-logo" />
					<div>
						<h1 class="sp-title">{{ pageData.title }}</h1>
						<p v-if="pageData.subtitle" class="sp-subtitle">{{ pageData.subtitle }}</p>
					</div>
				</div>
				<div class="sp-actions">
					<a v-if="pageData.rss_enabled && pageData.rss_url" :href="pageData.rss_url" target="_blank" class="rss-btn">
						RSS
					</a>
					<el-button @click="subscribeDialogVisible = true">{{ t('message.bubu.statusPage.subscribeBtn') }}</el-button>
					<AppearanceLocaleControls :show-fullscreen="false" />
				</div>
			</header>

			<!-- Global Health Banner -->
			<section
				class="health-banner"
				:style="{ backgroundColor: bannerStyle.bg, borderColor: bannerStyle.border, color: bannerStyle.text }"
			>
				<span class="health-dot" :style="{ backgroundColor: bannerStyle.dot }" />
				<span class="health-label">{{ overallLabel }}</span>
				<span class="health-time">{{ t('message.bubu.statusPage.updatedAt') }} {{ fmtTime(pageData.generated_at) }}</span>
			</section>

			<!-- Active Incidents -->
			<section v-if="pageData.active_notices.length > 0" class="sp-section">
				<h3 class="sec-title">{{ t('message.bubu.statusPage.activeIncidents') }}</h3>
				<div v-for="n in pageData.active_notices" :key="n.id" class="notice-card active-notice">
					<div class="notice-head">
						<div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
							<el-tag size="small" type="danger" effect="dark">{{ noticeStatusText(n.status, n.status_label) }}</el-tag>
							<b class="notice-title">{{ n.title }}</b>
						</div>
						<span class="notice-time">{{ fmtTime(n.started_at) }}</span>
					</div>
					<div v-if="n.affected_components.length" class="comp-chips">
						<el-tag v-for="cn in n.affected_components" :key="cn" size="small" type="warning" effect="plain">
							{{ cn }}
						</el-tag>
					</div>
					<div class="notice-updates">
						<div v-for="u in n.updates" :key="u.id" class="update-row">
							<div class="update-meta">
								<b>{{ noticeStatusText(u.status, u.status_label) }}</b>
								<span>{{ fmtTime(u.created_at) }}</span>
							</div>
							<div class="update-msg">{{ u.message }}</div>
						</div>
					</div>
				</div>
			</section>

			<!-- Scheduled Maintenance Banner -->
			<section v-if="pageData.maintenance_windows.length > 0" class="sp-section">
				<h3 class="sec-title">{{ t('message.bubu.statusPage.scheduledMaintenance') }}</h3>
				<div v-for="m in pageData.maintenance_windows" :key="m.id" class="maint-card">
					<div class="maint-top">
						<el-tag size="small" :type="m.active_now ? 'warning' : 'primary'" effect="light">
							{{ m.active_now ? t('message.bubu.statusPage.maintenanceActive') : t('message.bubu.statusPage.maintenanceUpcoming') }}
						</el-tag>
						<b>{{ m.title }}</b>
						<span class="maint-time">{{ fmtTime(m.next_start) }} ~ {{ fmtTime(m.next_end) }} ({{ m.timezone }})</span>
					</div>
					<div v-if="m.reason" class="maint-reason">{{ m.reason }}</div>
				</div>
			</section>

			<!-- Business Components & 90-Day Uptime Bars -->
			<section class="sp-section">
				<div class="sec-head">
					<h3 class="sec-title">{{ t('message.bubu.statusPage.componentsHeading') }}</h3>
					<div class="legend-row">
						<span><i :style="{ background: barColorMap.operational }" />{{ t('message.bubu.statusPage.operational') }}</span>
						<span><i :style="{ background: barColorMap.degraded }" />{{ t('message.bubu.statusPage.degradedPerf') }}</span>
						<span><i :style="{ background: barColorMap.partial_outage }" />{{ t('message.bubu.statusPage.partialOutageShort') }}</span>
						<span><i :style="{ background: barColorMap.major_outage }" />{{ t('message.bubu.statusPage.majorOutageShort') }}</span>
						<span><i :style="{ background: barColorMap.maintenance }" />{{ t('message.bubu.statusPage.underMaintenance') }}</span>
					</div>
				</div>

				<div v-for="grp in groupedComponents" :key="grp.groupKey" class="comp-group">
					<div class="comp-group-title">{{ grp.displayName }}</div>
					<div v-for="c in grp.items" :key="c.id" class="comp-card">
						<div class="comp-top">
							<div>
								<span class="comp-name">{{ c.name }}</span>
								<span v-if="c.description" class="comp-desc">{{ c.description }}</span>
							</div>
							<div class="comp-status-right">
								<el-tooltip placement="top" :content="t('message.bubu.statusPage.uptimeFormulaTip')">
									<span class="uptime-pct" style="cursor: help; border-bottom: 1px dashed var(--ah-border-strong)">
										{{ c.uptime_90d_pct.toFixed(2) }}%
									</span>
								</el-tooltip>
								<span class="status-pill" :style="{ color: barColorMap[c.status] || '#10b981' }">
									{{ componentStatusText(c.status, c.status_label) }}
								</span>
							</div>
						</div>
						<div class="uptime-bars">
							<el-tooltip
								v-for="bar in c.bars"
								:key="bar.date"
								placement="top"
								:content="bar.downtime_minutes > 0
									? t('message.bubu.statuspage.publicExtra.barTooltipWithDowntime', {
										date: bar.date,
										pct: bar.uptime_pct,
										minutes: bar.downtime_minutes,
									})
									: t('message.bubu.statuspage.publicExtra.barTooltip', {
										date: bar.date,
										pct: bar.uptime_pct,
									})"
							>
								<span
									class="u-bar"
									:style="{ backgroundColor: barColorMap[bar.status] || '#10b981' }"
								/>
							</el-tooltip>
						</div>
						<div class="bar-axis">
							<span>{{ t('message.bubu.statusPage.daysAgo90') }}</span>
							<el-tooltip placement="top" :content="t('message.bubu.statusPage.uptimeFormulaTip')">
								<span style="cursor: help">
									{{ t('message.bubu.statusPage.uptimeSummary', { pct: c.uptime_90d_pct.toFixed(2) }) }}
								</span>
							</el-tooltip>
							<span>{{ t('message.bubu.statusPage.today') }}</span>
						</div>
					</div>
				</div>
				<el-empty v-if="groupedComponents.length === 0" :description="t('message.bubu.statusPage.noComponents')" :image-size="60" />
			</section>

			<!-- Historical Notices -->
			<section class="sp-section">
				<h3 class="sec-title">{{ t('message.bubu.statusPage.recentUpdates') }}</h3>
				<div v-if="pageData.recent_notices.length === 0" class="clean-history">
					{{ t('message.bubu.statusPage.noRecentIncidents') }}
				</div>
				<div v-for="n in pageData.recent_notices" :key="n.id" class="notice-card">
					<div class="notice-head">
						<div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
							<el-tag size="small" :type="n.status === 'resolved' ? 'success' : 'warning'" effect="light">
								{{ noticeStatusText(n.status, n.status_label) }}
							</el-tag>
							<b class="notice-title">{{ n.title }}</b>
						</div>
						<span class="notice-time">{{ fmtTime(n.started_at) }}</span>
					</div>
					<div class="notice-updates">
						<div v-for="u in n.updates" :key="u.id" class="update-row">
							<div class="update-meta">
								<b>{{ noticeStatusText(u.status, u.status_label) }}</b>
								<span>{{ fmtTime(u.created_at) }}</span>
							</div>
							<div class="update-msg">{{ u.message }}</div>
						</div>
					</div>
				</div>
			</section>

			<footer class="sp-footer">
				<span>{{ pageData.footer_text || t('message.bubu.statusPage.poweredBy') }}</span>
			</footer>
		</div>

		<!-- Subscribe Dialog -->
		<el-dialog v-model="subscribeDialogVisible" :title="t('message.bubu.statusPage.subscribeDialogTitle')" width="460px">
			<el-form label-position="top">
				<el-form-item :label="t('message.bubu.statusPage.channelLabel')">
					<el-radio-group v-model="subForm.channel_type">
						<el-radio value="email">{{ t('message.bubu.statusPage.channelEmail') }}</el-radio>
						<el-radio value="webhook">{{ t('message.bubu.statusPage.channelWebhook') }}</el-radio>
					</el-radio-group>
				</el-form-item>
				<el-form-item :label="subForm.channel_type === 'email' ? t('message.bubu.statusPage.emailLabel') : t('message.bubu.statuspage.publicExtra.webhookUrlLabel')" required>
					<el-input
						v-model="subForm.target"
						:placeholder="subForm.channel_type === 'email' ? 'ops@example.com' : 'https://hooks.example.com/status'"
					/>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="subscribeDialogVisible = false">{{ t('message.bubu.common.cancel') }}</el-button>
				<el-button type="primary" :loading="subscribing" @click="handleSubscribe">
					{{ t('message.bubu.statusPage.subscribeSubmit') }}
				</el-button>
			</template>
		</el-dialog>
	</div>
</template>

<style scoped lang="scss">
.sp-shell {
	height: 100%;
	min-height: 100vh;
	overflow-y: auto;
	overflow-x: hidden;
	box-sizing: border-box;
	-webkit-overflow-scrolling: touch;
	background: var(--ah-bg, #f8fafc);
	color: var(--ah-ink, #0f172a);
	padding: 36px 20px 60px;
}
.sp-gate-controls {
	position: fixed;
	top: 20px;
	right: 24px;
	z-index: 20;
}
.sp-container {
	max-width: 920px;
	margin: 0 auto;
}
.sp-header {
	display: flex;
	justify-content: space-between;
	align-items: center;
	gap: 16px;
	margin-bottom: 24px;
	flex-wrap: wrap;
}
.sp-brand {
	display: flex;
	align-items: center;
	gap: 14px;
}
.sp-logo {
	height: 40px;
	max-width: 140px;
	object-fit: contain;
}
.sp-title {
	margin: 0;
	font-size: 24px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
}
.sp-subtitle {
	margin: 4px 0 0;
	font-size: 13px;
	color: var(--ah-ink-muted, #64748b);
}
.sp-actions {
	display: flex;
	align-items: center;
	gap: 8px;
}
.rss-btn {
	font-size: 13px;
	color: var(--ah-ink-secondary, #475569);
	text-decoration: none;
	border: 1px solid var(--ah-border, #cbd5e1);
	padding: 6px 12px;
	border-radius: 8px;
	background: var(--ah-surface, #fff);
	&:hover {
		color: var(--ah-ink-strong, #0f172a);
		border-color: var(--ah-border-strong, #94a3b8);
	}
}
.health-banner {
	display: flex;
	align-items: center;
	gap: 12px;
	padding: 16px 20px;
	border-radius: 10px;
	border: 1px solid;
	margin-bottom: 28px;
}
.health-dot {
	width: 12px;
	height: 12px;
	border-radius: 50%;
	flex-shrink: 0;
}
.health-label {
	font-size: 16px;
	font-weight: 600;
}
.health-time {
	margin-left: auto;
	font-size: 12px;
	opacity: 0.82;
}
.sp-section {
	margin-bottom: 30px;
}
.sec-head {
	display: flex;
	justify-content: space-between;
	align-items: center;
	flex-wrap: wrap;
	gap: 10px;
	margin-bottom: 12px;
}
.sec-title {
	margin: 0 0 12px;
	font-size: 16px;
	font-weight: 600;
	color: var(--ah-ink-strong, #1e293b);
}
.sec-head .sec-title {
	margin-bottom: 0;
}
.legend-row {
	display: flex;
	gap: 12px;
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
	flex-wrap: wrap;
	span {
		display: inline-flex;
		align-items: center;
		gap: 5px;
	}
	i {
		display: inline-block;
		width: 10px;
		height: 10px;
		border-radius: 2px;
	}
}
.comp-group {
	background: var(--ah-surface, #fff);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 10px;
	margin-bottom: 16px;
	overflow: hidden;
}
.comp-group-title {
	background: var(--ah-surface-subtle, #f8fafc);
	padding: 10px 18px;
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink-secondary, #475569);
	border-bottom: 1px solid var(--ah-border, #e2e8f0);
}
.comp-card {
	padding: 16px 18px;
	border-bottom: 1px solid var(--ah-border-subtle, #f1f5f9);
	&:last-child {
		border-bottom: none;
	}
}
.comp-top {
	display: flex;
	justify-content: space-between;
	align-items: center;
	gap: 12px;
	margin-bottom: 10px;
}
.comp-name {
	font-size: 14px;
	font-weight: 600;
	color: var(--ah-ink-strong, #0f172a);
}
.comp-desc {
	margin-left: 8px;
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
}
.comp-status-right {
	display: flex;
	align-items: center;
	gap: 12px;
}
.uptime-pct {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
	font-family: 'JetBrains Mono', Menlo, monospace;
}
.status-pill {
	font-size: 13px;
	font-weight: 600;
}
.uptime-bars {
	display: flex;
	gap: 2px;
	height: 28px;
	align-items: stretch;
}
.u-bar {
	flex: 1;
	border-radius: 2px;
	opacity: 0.9;
	transition: opacity 0.15s, transform 0.15s;
	&:hover {
		opacity: 1;
		transform: scaleY(1.1);
	}
}
.bar-axis {
	display: flex;
	justify-content: space-between;
	font-size: 11px;
	color: var(--ah-ink-muted, #94a3b8);
	margin-top: 6px;
}
.notice-card {
	background: var(--ah-surface, #fff);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 10px;
	padding: 16px 18px;
	margin-bottom: 12px;
	&.active-notice {
		border-left: 4px solid #ef4444;
	}
}
.notice-head {
	display: flex;
	justify-content: space-between;
	align-items: center;
	gap: 10px;
	margin-bottom: 8px;
}
.notice-title {
	font-size: 15px;
	color: var(--ah-ink-strong, #0f172a);
}
.notice-time {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
	font-family: 'JetBrains Mono', Menlo, monospace;
}
.comp-chips {
	display: flex;
	gap: 6px;
	flex-wrap: wrap;
	margin-bottom: 10px;
}
.notice-updates {
	display: flex;
	flex-direction: column;
	gap: 10px;
	border-top: 1px solid var(--ah-border-subtle, #f1f5f9);
	padding-top: 10px;
}
.update-row {
	font-size: 13px;
}
.update-meta {
	display: flex;
	gap: 10px;
	font-size: 12px;
	color: var(--ah-ink-secondary, #475569);
	margin-bottom: 3px;
}
.update-msg {
	color: var(--ah-ink, #334155);
	line-height: 1.65;
	white-space: pre-wrap;
}
.maint-card {
	background: var(--ah-tint-info-bg, #eff6ff);
	border: 1px solid var(--ah-tint-info-border, #bfdbfe);
	border-radius: 8px;
	padding: 12px 16px;
	margin-bottom: 10px;
}
.maint-top {
	display: flex;
	align-items: center;
	gap: 10px;
	flex-wrap: wrap;
	font-size: 13px;
}
.maint-time {
	margin-left: auto;
	font-size: 12px;
	color: var(--ah-tint-info-fg, #1d4ed8);
	font-family: 'JetBrains Mono', Menlo, monospace;
}
.maint-reason {
	margin-top: 6px;
	font-size: 12px;
	color: var(--ah-ink-secondary, #334155);
}
.clean-history {
	background: var(--ah-surface, #fff);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 10px;
	padding: 20px;
	text-align: center;
	color: var(--ah-ink-muted, #64748b);
	font-size: 13px;
}
.sp-footer {
	text-align: center;
	color: var(--ah-ink-muted, #94a3b8);
	font-size: 12px;
	margin-top: 40px;
	padding-top: 16px;
	border-top: 1px solid var(--ah-border, #e2e8f0);
}
.gate-card {
	max-width: 420px;
	margin: 10vh auto 0;
	background: var(--ah-surface, #fff);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 12px;
	padding: 32px 28px;
	text-align: center;
	box-shadow: 0 10px 25px rgba(15, 23, 42, 0.08);
}
.gate-icon {
	font-size: 36px;
	margin-bottom: 10px;
}
.gate-title {
	margin: 0 0 6px;
	font-size: 20px;
	color: var(--ah-ink-strong, #0f172a);
}
.gate-sub {
	margin: 0 0 8px;
	font-size: 13px;
	color: var(--ah-ink-muted, #64748b);
}
.gate-hint {
	margin: 0 0 20px;
	font-size: 13px;
	color: var(--ah-ink-secondary, #475569);
}
.gate-form {
	display: flex;
	flex-direction: column;
	gap: 12px;
}
</style>
