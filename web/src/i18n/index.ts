import { createI18n } from 'vue-i18n';
import pinia from '/@/stores/index';
import { storeToRefs } from 'pinia';
import { useThemeConfig } from '/@/stores/themeConfig';

// 定义语言国际化内容

/**
 * 说明：
 * 须在 pages 下新建文件夹（建议 `要国际化界面目录` 与 `i18n 目录` 相同，方便查找），
 * 注意国际化定义的字段，不要与原有的定义字段相同。
 * 1、/src/i18n/lang 下的 ts 为框架的国际化内容
 * 2、/src/i18n/pages 下的 ts 为各界面的国际化内容
 */

// element plus 自带国际化
import enLocale from 'element-plus/es/locale/lang/en';
import zhcnLocale from 'element-plus/es/locale/lang/zh-cn';
import zhtwLocale from 'element-plus/es/locale/lang/zh-tw';

// 定义变量内容
const messages: Record<string, any> = {};
const element: Record<string, any> = { en: enLocale, 'zh-cn': zhcnLocale, 'zh-tw': zhtwLocale };
const itemize: Record<string, any[]> = { en: [], 'zh-cn': [], 'zh-tw': [] };
const modules: Record<string, any> = import.meta.glob('./**/*.ts', { eager: true });

// 对自动引入的 modules 进行分类 en、zh-cn、zh-tw
// https://vitejs.cn/vite3-cn/guide/features.html#glob-import
for (const path in modules) {
	const key = path.match(/(\S+)\/(\S+).ts/);
	if (itemize[key![2]]) itemize[key![2]].push(modules[path].default);
	else itemize[key![2]] = modules[path];
}

function isPlainObject(val: unknown): val is Record<string, any> {
	return Boolean(val) && typeof val === 'object' && !Array.isArray(val);
}

function deepMergeObjects(target: Record<string, any>, source: Record<string, any>): Record<string, any> {
	const out: Record<string, any> = { ...target };
	for (const [k, v] of Object.entries(source || {})) {
		if (isPlainObject(v) && isPlainObject(out[k])) {
			out[k] = deepMergeObjects(out[k], v);
		} else {
			out[k] = v;
		}
	}
	return out;
}

// 递归合并同语言下的全部模块化词典（支持按业务域拆分 bubusentry/<domain>/{zh-cn,en}.ts）
function mergeArrObj(list: Record<string, any[]>, key: string) {
	let obj: Record<string, any> = {};
	list[key].forEach((i: EmptyObjectType) => {
		if (isPlainObject(i)) {
			obj = deepMergeObjects(obj, i);
		}
	});
	return obj;
}

// 处理最终格式
for (const key in itemize) {
	messages[key] = {
		name: key,
		el: element[key].el,
		message: mergeArrObj(itemize, key),
	};
}

// 读取持久化语言（优先 bubusentry_locale，避免首屏回闪默认中文）
const stores = useThemeConfig(pinia);
const { themeConfig } = storeToRefs(stores);

function resolveInitialLocale(): 'zh-cn' | 'en' {
	try {
		if (typeof window !== 'undefined' && window.localStorage) {
			const stored = window.localStorage.getItem('bubusentry_locale');
			if (stored === 'en' || stored === 'zh-cn') return stored;
		}
	} catch {
		// ignore storage errors
	}
	return themeConfig.value.globalI18n === 'en' ? 'en' : 'zh-cn';
}

const initialLocale = resolveInitialLocale();
themeConfig.value.globalI18n = initialLocale;

// 导出语言国际化（显式声明非递归消息 Schema，避免 TS 4.9 在 main.ts 等处触发 TS2589）
// https://vue-i18n.intlify.dev/guide/essentials/fallback.html#explicit-fallback-with-one-locale
type FlatLocaleSchema = Record<string, string>;

export const i18n = createI18n<[FlatLocaleSchema], 'zh-cn' | 'en' | 'zh-tw', false>({
	legacy: false,
	silentTranslationWarn: true,
	missingWarn: false,
	silentFallbackWarn: true,
	fallbackWarn: false,
	locale: initialLocale,
	fallbackLocale: zhcnLocale.name as 'zh-cn',
	messages: messages as Record<'zh-cn' | 'en' | 'zh-tw', FlatLocaleSchema>,
});
