<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import type { AiEvidenceRef, AiEvidenceReport, AiRunDegradationInfo } from '/@/api/bubusentry/aiops';
import MarkdownView from './MarkdownView.vue';

const props = defineProps<{
	report?: AiEvidenceReport | null;
	degradation?: AiRunDegradationInfo | null;
}>();

const router = useRouter();
const { t } = useI18n();

type EvidenceTab = 'inferences' | 'facts' | 'gaps' | 'all';
const activeTab = ref<EvidenceTab>('inferences');

function pickDefaultTab(r?: AiEvidenceReport | null): EvidenceTab {
	if (!r) return 'inferences';
	if (r.inferences && r.inferences.length > 0) return 'inferences';
	if (r.facts && r.facts.length > 0) return 'facts';
	return 'gaps';
}

watch(
	() => props.report,
	(next) => {
		activeTab.value = pickDefaultTab(next);
	},
	{ immediate: true }
);

const hasSections = computed(() => {
	const r = props.report;
	if (!r) return false;
	return (
		(r.facts && r.facts.length > 0) ||
		(r.inferences && r.inferences.length > 0) ||
		(r.unverified_gaps && r.unverified_gaps.length > 0)
	);
});

function alertTypeForDegradation(info: AiRunDegradationInfo | null | undefined) {
	if (!info) return 'info';
	if (info.severity === 'error') return 'error';
	if (info.severity === 'warning') return 'warning';
	return 'info';
}

function sourceLabel(src?: string) {
	if (src === 'tool_degraded') return t('message.bubu.components.evidence.sourceToolDegraded');
	if (src === 'citation_guard') return t('message.bubu.components.evidence.sourceCitationGuard');
	if (src === 'context_gap') return t('message.bubu.components.evidence.sourceContextGap');
	return t('message.bubu.components.evidence.sourceToVerify');
}

function openCitation(refItem: AiEvidenceRef) {
	if (!refItem.verified || !refItem.route_path) return;
	router.push({
		path: refItem.route_path,
		query: refItem.route_query || {},
	});
}
</script>

<template>
	<div v-if="degradation?.degraded || hasSections" class="ev-wrap">
		<el-alert
			v-if="degradation?.degraded"
			:type="alertTypeForDegradation(degradation)"
			:closable="false"
			show-icon
			class="ev-degrade-alert"
			:title="degradation.title"
			:description="degradation.detail"
		/>

		<template v-if="hasSections && report">
			<!-- Progressive Focus Segment Bar (4px grid + concentric inner radii) -->
			<div class="ev-focus-bar">
				<div class="ev-seg-group" role="tablist">
					<button
						type="button"
						class="ev-seg-btn is-inf"
						:class="{ active: activeTab === 'inferences' }"
						@click="activeTab = 'inferences'"
					>
						<span>{{ t('message.bubu.components.evidence.tabInferences') }}</span>
						<span class="ev-seg-cnt">{{ report.inferences.length }}</span>
					</button>
					<button
						type="button"
						class="ev-seg-btn is-facts"
						:class="{ active: activeTab === 'facts' }"
						@click="activeTab = 'facts'"
					>
						<span>{{ t('message.bubu.components.evidence.tabFacts') }}</span>
						<span class="ev-seg-cnt">
							{{
								report.stats?.total_refs > 0
									? `${report.stats.verified_refs}/${report.stats.total_refs}`
									: report.facts.length
							}}
						</span>
					</button>
					<button
						type="button"
						class="ev-seg-btn is-gaps"
						:class="{ active: activeTab === 'gaps', 'has-warn': report.stats?.has_tool_failures || report.stats?.invalid_refs > 0 }"
						@click="activeTab = 'gaps'"
					>
						<span>{{ t('message.bubu.components.evidence.tabGaps') }}</span>
						<span class="ev-seg-cnt">{{ report.unverified_gaps.length }}</span>
					</button>
				</div>
				<button
					type="button"
					class="ev-all-toggle"
					:class="{ active: activeTab === 'all' }"
					@click="activeTab = activeTab === 'all' ? pickDefaultTab(report) : 'all'"
				>
					{{ t('message.bubu.components.evidence.tabAll') }}
				</button>
			</div>

			<div :class="activeTab === 'all' ? 'ev-grid' : 'ev-single'">
				<!-- Section 2: Inferences & Recommended Actions (Primary Focus) -->
				<div v-if="activeTab === 'inferences' || activeTab === 'all'" class="ev-card is-inf">
					<div class="ev-card-head">
						<span class="ev-card-title">
							{{ t('message.bubu.components.evidence.inferencesTitle') }}
						</span>
						<el-tag size="small" type="warning" effect="plain">
							{{ t('message.bubu.components.evidence.readOnlyBadge') }}
						</el-tag>
					</div>
					<ul v-if="report.inferences.length > 0" class="ev-list">
						<li v-for="(inf, idx) in report.inferences" :key="idx" class="ev-item">
							<MarkdownView class="ev-item-text" :content="inf.text" compact inline />
						</li>
					</ul>
					<div v-else class="ev-empty">{{ t('message.bubu.components.evidence.inferencesEmpty') }}</div>
				</div>

				<!-- Section 1: Verified Facts & Internal References -->
				<div v-if="activeTab === 'facts' || activeTab === 'all'" class="ev-card is-facts">
					<div class="ev-card-head">
						<span class="ev-card-title">
							{{ t('message.bubu.components.evidence.factsTitle') }}
						</span>
						<div class="ev-head-badges">
							<el-tag v-if="report.stats?.total_refs > 0" size="small" type="success" effect="plain">
								{{ t('message.bubu.components.evidence.verifiedCount', { verified: report.stats.verified_refs, total: report.stats.total_refs }) }}
							</el-tag>
							<el-tag v-if="report.stats?.invalid_refs > 0" size="small" type="danger" effect="dark">
								{{ t('message.bubu.components.evidence.blockedInvalidRefs', { count: report.stats.invalid_refs }) }}
							</el-tag>
						</div>
					</div>
					<ul v-if="report.facts.length > 0" class="ev-list">
						<li v-for="(f, idx) in report.facts" :key="idx" class="ev-item">
							<MarkdownView class="ev-item-text" :content="f.summary" compact inline />
							<div v-if="f.refs && f.refs.length > 0" class="ev-ref-row">
								<button
									v-for="(rf, rIdx) in f.refs"
									:key="`${rf.ref_type}-${rf.ref_id}-${rIdx}`"
									type="button"
									class="ev-ref-chip"
									:class="rf.verified ? 'is-ok' : 'is-bad'"
									:title="rf.verified ? t('message.bubu.components.evidence.openVerifiedRefTitle') : (rf.verify_reason || t('message.bubu.components.evidence.refNotFoundTitle'))"
									:disabled="!rf.verified || !rf.route_path"
									@click="openCitation(rf)"
								>
									<span>{{ rf.verified ? '✓' : '⚠' }}</span>
									<span>{{ rf.label }}</span>
									<span v-if="rf.verified && rf.route_path">↗</span>
								</button>
							</div>
						</li>
					</ul>
					<div v-else class="ev-empty">
						{{ t('message.bubu.components.evidence.factsEmpty') }}
					</div>
				</div>

				<!-- Section 3: Missing Info / Unverified Gaps -->
				<div v-if="activeTab === 'gaps' || activeTab === 'all'" class="ev-card is-gaps">
					<div class="ev-card-head">
						<span class="ev-card-title">
							{{ t('message.bubu.components.evidence.gapsTitle') }}
						</span>
						<el-tag v-if="report.stats?.has_tool_failures" size="small" type="danger" effect="plain">
							{{ t('message.bubu.components.evidence.degradedToolsBadge') }}
						</el-tag>
					</div>
					<ul v-if="report.unverified_gaps.length > 0" class="ev-list">
						<li v-for="(gap, idx) in report.unverified_gaps" :key="idx" class="ev-item">
							<div class="ev-gap-row">
								<el-tag
									size="small"
									class="ev-gap-tag"
									:type="gap.source === 'citation_guard' || gap.source === 'tool_degraded' ? 'danger' : 'info'"
									effect="plain"
								>
									{{ sourceLabel(gap.source) }}
								</el-tag>
								<MarkdownView class="ev-item-text" :content="gap.text" compact inline />
							</div>
						</li>
					</ul>
					<div v-else class="ev-empty">{{ t('message.bubu.components.evidence.gapsEmpty') }}</div>
				</div>
			</div>
		</template>
	</div>
</template>

<style scoped>
.ev-wrap {
	display: flex;
	flex-direction: column;
	gap: var(--ah-space-3, 12px);
	margin: var(--ah-space-2, 8px) 0 var(--ah-space-3, 12px);
}
.ev-degrade-alert {
	border-radius: var(--ah-radius-card, 12px);
}
.ev-focus-bar {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: var(--ah-space-2, 8px);
	flex-wrap: wrap;
}
.ev-seg-group {
	display: inline-flex;
	align-items: center;
	gap: var(--ah-space-1, 4px);
	padding: var(--ah-space-1, 4px);
	background: var(--ah-surface-subtle, #f1f5f9);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: var(--ah-radius-card, 12px);
	flex-wrap: wrap;
}
.ev-seg-btn {
	display: inline-flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
	padding: var(--ah-space-1, 4px) var(--ah-space-3, 12px);
	border-radius: var(--ah-radius-card-inner, 8px);
	border: 1px solid transparent;
	background: transparent;
	color: var(--ah-ink-secondary, #475569);
	font-size: 12.5px;
	font-weight: 500;
	cursor: pointer;
	transition: all 0.15s ease;
}
.ev-seg-btn:hover {
	color: var(--ah-ink-strong, #0f172a);
	background: var(--ah-surface-hover, #e2e8f0);
}
.ev-seg-btn.active {
	background: var(--ah-surface, #ffffff);
	color: var(--ah-ink-strong, #0f172a);
	border-color: var(--ah-border, #e2e8f0);
	font-weight: 600;
	box-shadow: 0 1px 2px rgba(15, 23, 42, 0.06);
}
.ev-seg-btn.is-inf.active {
	border-color: var(--ah-tint-warn-border, #fde68a);
	color: var(--ah-tint-warn-fg, #b45309);
}
.ev-seg-btn.is-facts.active {
	border-color: var(--ah-tint-success-border, #bbf7d0);
	color: var(--ah-tint-success-fg, #15803d);
}
.ev-seg-btn.is-gaps.has-warn .ev-seg-cnt {
	background: var(--ah-tint-danger-pill, #fee2e2);
	color: var(--ah-tint-danger-fg, #b91c1c);
}
.ev-seg-cnt {
	display: inline-flex;
	align-items: center;
	justify-content: center;
	min-width: 20px;
	padding: 0 6px;
	height: 18px;
	border-radius: var(--ah-radius-pill, 999px);
	font-size: 11px;
	font-weight: 600;
	background: var(--ah-border-subtle, #e2e8f0);
	color: var(--ah-ink-secondary, #475569);
}
.ev-all-toggle {
	padding: var(--ah-space-1, 4px) var(--ah-space-3, 12px);
	border-radius: var(--ah-radius-md, 8px);
	border: 1px solid var(--ah-border, #e2e8f0);
	background: var(--ah-surface, #ffffff);
	color: var(--ah-ink-muted, #64748b);
	font-size: 12px;
	cursor: pointer;
	transition: all 0.15s ease;
}
.ev-all-toggle:hover,
.ev-all-toggle.active {
	color: var(--ah-tint-info-fg, #1d4ed8);
	border-color: var(--ah-tint-info-border, #bfdbfe);
	background: var(--ah-tint-info-bg, #eff6ff);
}
.ev-single {
	display: block;
}
.ev-grid {
	display: grid;
	grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
	gap: var(--ah-space-3, 12px);
}
.ev-card {
	border-radius: var(--ah-radius-card, 12px);
	border: 1px solid var(--ah-border, #e2e8f0);
	background: var(--ah-surface-subtle, #f8fafc);
	padding: var(--ah-space-4, 16px);
	display: flex;
	flex-direction: column;
	gap: var(--ah-space-3, 12px);
}
.ev-card.is-facts {
	border-color: var(--ah-tint-success-border, #bbf7d0);
	background: var(--ah-tint-success-bg, #f0fdf4);
}
.ev-card.is-inf {
	border-color: var(--ah-tint-warn-border, #fde68a);
	background: var(--ah-tint-warn-bg, #fffbeb);
}
.ev-card.is-gaps {
	border-color: var(--ah-border, #e2e8f0);
	background: var(--ah-surface-subtle, #f8fafc);
}
:global(html.dark) .ev-card.is-facts {
	border-color: rgba(34, 197, 94, 0.35);
	background: rgba(16, 185, 129, 0.09);
}
:global(html.dark) .ev-card.is-inf {
	border-color: rgba(245, 158, 11, 0.35);
	background: rgba(245, 158, 11, 0.09);
}
.ev-card-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: var(--ah-space-2, 8px);
	flex-wrap: wrap;
}
.ev-card-title {
	font-size: 13px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
}
.ev-head-badges {
	display: flex;
	align-items: center;
	gap: var(--ah-space-1, 4px);
}
.ev-list {
	margin: 0;
	padding-left: var(--ah-space-4, 16px);
	display: flex;
	flex-direction: column;
	gap: var(--ah-space-2, 8px);
}
.ev-item {
	font-size: 13px;
	line-height: 1.6;
	color: var(--ah-ink, #1e293b);
}
.ev-item-text {
	display: block;
	font-size: 13px;
	line-height: 1.6;
	color: inherit;
	word-break: break-word;
	min-width: 0;
}
.ev-gap-row .ev-item-text {
	flex: 1;
}
.ev-gap-tag {
	flex-shrink: 0;
	margin-top: 2px;
}
.ev-ref-row {
	display: flex;
	flex-wrap: wrap;
	gap: var(--ah-space-2, 8px);
	margin-top: var(--ah-space-2, 8px);
}
.ev-ref-chip {
	display: inline-flex;
	align-items: center;
	gap: var(--ah-space-1, 4px);
	padding: 2px var(--ah-space-2, 8px);
	border-radius: var(--ah-radius-pill, 999px);
	font-size: 11.5px;
	border: 1px solid transparent;
	transition: all 0.15s;
}
.ev-ref-chip.is-ok {
	background: var(--ah-surface, #ffffff);
	border-color: #86efac;
	color: var(--ah-tint-success-fg, #166534);
	cursor: pointer;
}
:global(html.dark) .ev-ref-chip.is-ok {
	border-color: rgba(34, 197, 94, 0.45);
	color: #6ee7b7;
}
.ev-ref-chip.is-ok:hover {
	background: #dcfce7;
	border-color: #22c55e;
}
:global(html.dark) .ev-ref-chip.is-ok:hover {
	background: rgba(16, 185, 129, 0.22);
}
.ev-ref-chip.is-bad {
	background: var(--ah-tint-danger-bg, #fef2f2);
	border-color: var(--ah-tint-danger-border, #fca5a5);
	color: var(--ah-tint-danger-fg, #b91c1c);
	text-decoration: line-through;
	cursor: not-allowed;
}
:global(html.dark) .ev-ref-chip.is-bad {
	background: rgba(239, 68, 68, 0.16);
	border-color: rgba(248, 113, 113, 0.45);
	color: #fca5a5;
}
.ev-gap-row {
	display: flex;
	align-items: flex-start;
	gap: var(--ah-space-2, 8px);
}
.ev-empty {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
}
</style>
