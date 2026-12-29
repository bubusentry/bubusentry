import type { App } from 'vue';
import { wavesDirective, dragDirective } from '/@/directive/customDirective';
import { resizeObDirective } from '/@/directive/sizeDirective';

export function directive(app: App) {
	wavesDirective(app);
	dragDirective(app);
	resizeObDirective(app);
}
