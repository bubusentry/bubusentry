<script setup lang="ts">
const props = withDefaults(
	defineProps<{
		total: number;
		page: number;
		pageSize: number;
		pageSizes?: number[];
		small?: boolean;
		hideOnSinglePage?: boolean;
	}>(),
	{
		pageSizes: () => [10, 20, 50, 100],
		small: false,
		hideOnSinglePage: false,
	}
);

const emit = defineEmits<{
	(e: 'update:page', value: number): void;
	(e: 'update:pageSize', value: number): void;
	(e: 'change', payload: { page: number; pageSize: number }): void;
}>();

function handleCurrentChange(val: number) {
	emit('update:page', val);
	emit('change', { page: val, pageSize: props.pageSize });
}

function handleSizeChange(val: number) {
	emit('update:pageSize', val);
	emit('update:page', 1);
	emit('change', { page: 1, pageSize: val });
}
</script>

<template>
	<div v-if="!hideOnSinglePage || total > pageSize" class="ah-pagination-bar">
		<el-pagination
			background
			:size="small ? 'small' : 'default'"
			:current-page="page"
			:page-size="pageSize"
			:page-sizes="pageSizes"
			:total="total"
			:layout="small ? 'total, prev, pager, next' : 'total, sizes, prev, pager, next, jumper'"
			@current-change="handleCurrentChange"
			@size-change="handleSizeChange"
		/>
	</div>
</template>

<style scoped lang="scss">
.ah-pagination-bar {
	display: flex;
	justify-content: flex-end;
	align-items: center;
	flex-wrap: wrap;
	width: 100%;
	max-width: 100%;
	margin-top: 14px;
	padding-top: 10px;
	border-top: 1px solid var(--ah-border-subtle, #f1f5f9);
	overflow: visible;

	:deep(.el-pagination) {
		display: flex;
		flex-wrap: wrap;
		justify-content: flex-end;
		align-items: center;
		row-gap: 8px;
		max-width: 100%;
	}
}
</style>
