/** 必填 aria-label 或 aria-labelledby，size 仅限两种图标尺寸。Enter / 空格沿用原生按钮。 */
import { Button, type ButtonProps } from './button';

export type IconButtonProps = Omit<ButtonProps, 'size'> & { size?: 'icon' | 'icon-sm' } &
  ({ 'aria-label': string } | { 'aria-labelledby': string });

export function IconButton({ size = 'icon', ...props }: IconButtonProps) {
  if (!props['aria-label']?.trim() && !props['aria-labelledby']?.trim()) {
    throw new Error('IconButton requires aria-label or aria-labelledby');
  }
  return <Button size={size} {...props} />;
}
