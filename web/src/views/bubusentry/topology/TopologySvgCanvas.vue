<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { TopologyGraphEdge, TopologyGraphItem, TopologyGraphNode } from '/@/api/bubusentry/incident';

const props = defineProps<{
	loading: boolean;
	activeGraph: TopologyGraphItem | null;
	activeGraphId: number | null;
	graphNodes: TopologyGraphNode[];
	graphEdges: TopologyGraphEdge[];
	selectedNodeId: string | null;
}>();

const emit = defineEmits<{
	(e: 'toggle-node', nodeId: string): void;
	(e: 'select-graph', gid: number | null): void;
	(e: 'jump-incident', incidentId: number): void;
	(e: 'jump-node-alerts', node: TopologyGraphNode): void;
	(e: 'node-alert-badge-click', node: TopologyGraphNode): void;
}>();

const { t } = useI18n();

const selectedNodeObj = computed(() => props.graphNodes.find((n) => n.id === props.selectedNodeId) || null);

// Deterministic layered layout (upstream left -> downstream right)
const svgLayout = computed(() => {
	const nodes = props.graphNodes;
	const gEdges = props.graphEdges;
	if (nodes.length === 0) {
		return {
			width: 720,
			height: 220,
			positioned: [] as Array<TopologyGraphNode & { x: number; y: number }>,
			lines: [] as any[],
		};
	}

	const inDeg = new Map<string, number>();
	const adj = new Map<string, string[]>();
	for (const n of nodes) {
		inDeg.set(n.id, 0);
		adj.set(n.id, []);
	}
	for (const e of gEdges) {
		if (adj.has(e.upstream) && inDeg.has(e.downstream)) {
			adj.get(e.upstream)!.push(e.downstream);
			inDeg.set(e.downstream, (inDeg.get(e.downstream) || 0) + 1);
		}
	}

	const layerMap = new Map<string, number>();
	const queue: string[] = [];
	for (const [id, deg] of inDeg.entries()) {
		if (deg === 0) {
			layerMap.set(id, 0);
			queue.push(id);
		}
	}
	while (queue.length > 0) {
		const curr = queue.shift()!;
		const currLayer = layerMap.get(curr) || 0;
		for (const nxt of adj.get(curr) || []) {
			const nextLayer = Math.min(6, Math.max(layerMap.get(nxt) || 0, currLayer + 1));
			layerMap.set(nxt, nextLayer);
			inDeg.set(nxt, (inDeg.get(nxt) || 1) - 1);
			if ((inDeg.get(nxt) || 0) <= 0) queue.push(nxt);
		}
	}
	for (const n of nodes) {
		if (!layerMap.has(n.id)) layerMap.set(n.id, 1);
	}

	const buckets = new Map<number, TopologyGraphNode[]>();
	for (const n of nodes) {
		const lv = layerMap.get(n.id) || 0;
		if (!buckets.has(lv)) buckets.set(lv, []);
		buckets.get(lv)!.push(n);
	}

	const colWidth = 248;
	const rowHeight = 82;
	const padX = 36;
	const padY = 38;
	const maxCols = Math.max(...Array.from(buckets.keys()), 0) + 1;
	const maxRows = Math.max(...Array.from(buckets.values()).map((b) => b.length), 1);

	const posMap = new Map<string, { x: number; y: number }>();
	const positioned: Array<TopologyGraphNode & { x: number; y: number }> = [];
	for (let c = 0; c < maxCols; c++) {
		const colNodes = buckets.get(c) || [];
		colNodes.forEach((n, r) => {
			const x = padX + c * colWidth;
			const y = padY + r * rowHeight;
			posMap.set(n.id, { x, y });
			positioned.push({ ...n, x, y });
		});
	}

	const lines = gEdges
		.map((e) => {
			const p1 = posMap.get(e.upstream);
			const p2 = posMap.get(e.downstream);
			if (!p1 || !p2) return null;
			const highlighted =
				!props.selectedNodeId || e.upstream === props.selectedNodeId || e.downstream === props.selectedNodeId;
			return {
				...e,
				x1: p1.x + 184,
				y1: p1.y + 24,
				x2: p2.x,
				y2: p2.y + 24,
				highlighted,
			};
		})
		.filter(Boolean);

	return {
		width: Math.max(760, padX * 2 + maxCols * colWidth),
		height: Math.max(210, padY * 2 + maxRows * rowHeight),
		positioned,
		lines,
	};
});
</script>

<template>
	<el-card shadow="never" class="graph-card" v-loading="loading">
		<template #header>
			<div class="card-head">
				<span>
					{{
						activeGraph
							? t('message.bubu.topology.graphCardTitleActive', { name: activeGraph.name })
							: t('message.bubu.topology.graphCardTitleGlobal')
					}}
				</span>
				<div style="display: flex; align-items: center; gap: 8px">
					<el-tag size="small" type="info" effect="plain">
						{{ t('message.bubu.topology.nodeCountTag', { count: graphNodes.length }) }}
					</el-tag>
					<el-tag size="small" type="info" effect="plain">
						{{ t('message.bubu.topology.edgeCountTag', { count: graphEdges.length }) }}
					</el-tag>
					<el-button
						v-if="selectedNodeId"
						size="small"
						link
						type="primary"
						@click="emit('toggle-node', selectedNodeId)"
					>
						{{ t('message.bubu.topology.clearFilterBtn', { node: selectedNodeId }) }}
					</el-button>
				</div>
			</div>
		</template>

		<!-- Cross-Business Shared Hub Inspector Bar -->
		<div v-if="selectedNodeObj && selectedNodeObj.is_shared_hub" class="shared-hub-bar">
			<span>
				🔀 <b>{{ selectedNodeObj.id }}</b> {{ t('message.bubu.topology.sharedHubIntro') }}
				<b>{{ selectedNodeObj.graphs.length }}</b> {{ t('message.bubu.topology.sharedHubGraphsSuffix') }}
			</span>
			<div class="shared-hub-links">
				<el-tag
					v-for="sg in selectedNodeObj.graphs"
					:key="sg.id"
					size="small"
					:type="sg.id === activeGraphId ? 'primary' : 'info'"
					style="cursor: pointer"
					@click="emit('select-graph', sg.id)"
				>
					{{ sg.name }}
				</el-tag>
				<el-button
					v-if="activeGraphId !== null"
					size="small"
					link
					type="primary"
					@click="emit('select-graph', null)"
				>
					{{ t('message.bubu.topology.viewGlobalImpactBtn') }}
				</el-button>
			</div>
		</div>

		<!-- Node Active Alerts & Correlated Incidents Action Bar -->
		<div
			v-if="selectedNodeObj && (selectedNodeObj.firing_alerts > 0 || (selectedNodeObj.active_incidents?.length || 0) > 0)"
			class="node-alert-bar"
		>
			<div class="node-alert-left">
				<span>
					🔥 <b>{{ selectedNodeObj.id }}</b> {{ t('message.bubu.topology.nodeAlertActivePrefix') }}
					<b>{{ selectedNodeObj.firing_alerts }}</b> {{ t('message.bubu.topology.nodeAlertActiveSuffix') }}
				</span>
				<template v-if="selectedNodeObj.active_incidents?.length">
					<span class="node-alert-sep">{{ t('message.bubu.topology.correlatedIncidentsSep') }}</span>
					<el-tag
						v-for="inc in selectedNodeObj.active_incidents"
						:key="inc.id"
						size="small"
						type="danger"
						effect="dark"
						style="cursor: pointer"
						:title="t('message.bubu.topology.incidentLinkTooltip', { no: inc.incident_no, severity: inc.severity, title: inc.title })"
						@click="emit('jump-incident', inc.id)"
					>
						{{ inc.incident_no }} ({{ inc.severity }}) ↗
					</el-tag>
				</template>
				<span v-else class="node-alert-muted">{{ t('message.bubu.topology.noCorrelatedIncidents') }}</span>
			</div>
			<el-button size="small" link type="danger" @click="emit('jump-node-alerts', selectedNodeObj)">
				{{ t('message.bubu.topology.viewNodeAlertsBtn', { count: selectedNodeObj.firing_alerts }) }}
			</el-button>
		</div>

		<el-empty
			v-if="graphNodes.length === 0"
			:description="t('message.bubu.topology.emptyGraphDesc')"
			:image-size="64"
		/>
		<div v-else class="svg-scroll">
			<svg :width="svgLayout.width" :height="svgLayout.height" class="topo-svg">
				<defs>
					<marker
						id="ah-arrow"
						viewBox="0 0 10 10"
						refX="9"
						refY="5"
						markerWidth="6"
						markerHeight="6"
						orient="auto-start-reverse"
					>
						<path d="M 0 1 L 10 5 L 0 9 z" fill="#94a3b8" />
					</marker>
					<marker
						id="ah-arrow-active"
						viewBox="0 0 10 10"
						refX="9"
						refY="5"
						markerWidth="6"
						markerHeight="6"
						orient="auto-start-reverse"
					>
						<path d="M 0 1 L 10 5 L 0 9 z" fill="#3b82f6" />
					</marker>
				</defs>

				<g v-for="line in svgLayout.lines" :key="line.id">
					<path
						:d="`M ${line.x1} ${line.y1} C ${(line.x1 + line.x2) / 2} ${line.y1}, ${(line.x1 + line.x2) / 2} ${line.y2}, ${line.x2} ${line.y2}`"
						fill="none"
						:stroke="line.highlighted ? (selectedNodeId ? '#3b82f6' : '#94a3b8') : '#e2e8f0'"
						:stroke-width="line.highlighted ? 2 : 1.2"
						:marker-end="line.highlighted && selectedNodeId ? 'url(#ah-arrow-active)' : 'url(#ah-arrow)'"
					/>
				</g>

				<g
					v-for="node in svgLayout.positioned"
					:key="node.id"
					:transform="`translate(${node.x}, ${node.y})`"
					class="topo-node"
					@click="emit('toggle-node', node.id)"
				>
					<title>
						{{
							node.is_shared_hub
								? t('message.bubu.topology.nodeSharedTitle', {
										id: node.id,
										graphs: node.graphs.map((g) => g.name).join(t('message.bubu.topology.listSeparator')),
									})
								: node.id
						}}
					</title>
					<rect
						width="184"
						height="48"
						rx="8"
						:fill="
							node.firing_alerts > 0
								? '#fef2f2'
								: selectedNodeId === node.id
								? '#eff6ff'
								: node.is_shared_hub
								? '#faf5ff'
								: '#ffffff'
						"
						:stroke="
							node.firing_alerts > 0
								? '#ef4444'
								: selectedNodeId === node.id
								? '#3b82f6'
								: node.is_shared_hub
								? '#9333ea'
								: '#cbd5e1'
						"
						:stroke-width="selectedNodeId === node.id || node.firing_alerts > 0 || node.is_shared_hub ? 2 : 1.2"
					/>
					<text x="10" y="18" font-size="10" fill="#64748b" class="mono">{{ node.key }}</text>
					<text x="10" y="36" font-size="12" font-weight="600" fill="#0f172a">
						{{ node.value.length > 20 ? node.value.slice(0, 19) + '…' : node.value }}
					</text>
					<!-- Shared Cross-Business Hub Pill -->
					<g v-if="node.is_shared_hub" transform="translate(114, -8)">
						<rect width="72" height="17" rx="8.5" fill="#9333ea" />
						<text x="36" y="11.5" text-anchor="middle" font-size="9.5" font-weight="600" fill="#fff">
							{{ t('message.bubu.topology.sharedHubPill', { count: node.graphs.length }) }}
						</text>
					</g>
					<!-- Firing Alerts Pill -->
					<g
						v-if="node.firing_alerts > 0"
						:transform="node.is_shared_hub ? 'translate(148, 36)' : 'translate(148, -8)'"
						class="topo-alert-pill"
						@click.stop="emit('node-alert-badge-click', node)"
					>
						<title>
							{{
								node.active_incidents?.length
									? t('message.bubu.topology.alertPillTooltipWithIncidents', {
											count: node.firing_alerts,
											incidents: node.active_incidents
												.map((i) => i.incident_no)
												.join(t('message.bubu.topology.listSeparator')),
										})
									: t('message.bubu.topology.alertPillTooltip', { count: node.firing_alerts })
							}}
						</title>
						<rect width="38" height="17" rx="8.5" fill="#ef4444" />
						<text x="19" y="11.5" text-anchor="middle" font-size="9.5" font-weight="600" fill="#fff">
							{{ t('message.bubu.topology.firingBadge', { count: node.firing_alerts }) }}
						</text>
					</g>
				</g>
			</svg>
		</div>
	</el-card>
</template>

<style scoped lang="scss">
.graph-card {
	margin-bottom: 14px;
	border-radius: 6px;
}
.card-head {
	display: flex;
	justify-content: space-between;
	align-items: center;
	font-size: 13px;
	font-weight: 600;
}
.shared-hub-bar {
	background: var(--ah-tint-purple-bg, #faf5ff);
	border: 1px solid var(--ah-tint-purple-border, #e9d5ff);
	border-radius: 6px;
	padding: 8px 12px;
	margin-bottom: 10px;
	font-size: 12px;
	color: var(--ah-tint-purple-fg, #581c87);
	display: flex;
	flex-wrap: wrap;
	align-items: center;
	gap: 8px;
}
.shared-hub-links {
	display: flex;
	flex-wrap: wrap;
	align-items: center;
	gap: 6px;
}
.node-alert-bar {
	background: var(--ah-tint-danger-bg, #fef2f2);
	border: 1px solid var(--ah-tint-danger-border, #fecaca);
	border-radius: 6px;
	padding: 8px 12px;
	margin-bottom: 10px;
	font-size: 12px;
	color: var(--ah-tint-danger-fg, #991b1b);
	display: flex;
	flex-wrap: wrap;
	justify-content: space-between;
	align-items: center;
	gap: 8px;
}
.node-alert-left {
	display: flex;
	flex-wrap: wrap;
	align-items: center;
	gap: 6px;
}
.node-alert-sep {
	color: var(--ah-tint-danger-fg, #b91c1c);
}
.node-alert-muted {
	color: #9ca3af;
}
.topo-alert-pill {
	cursor: pointer;
}
.svg-scroll {
	overflow-x: auto;
	background: var(--ah-surface-subtle, #f8fafc);
	border-radius: 6px;
	border: 1px solid var(--ah-border, #e5e7eb);
}
.topo-node {
	cursor: pointer;
}
.mono {
	font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, monospace;
	font-size: 12px;
}
</style>
