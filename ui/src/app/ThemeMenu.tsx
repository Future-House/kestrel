import { Button } from '@feathers/components/button';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from '@feathers/components/dropdown-menu';
import { useTheme } from '@feathers/components/theme-provider';
import { Asleep, Light, Screen } from '@feathers/icons';

const OPTIONS = [
  { value: 'light', label: 'Light', Icon: Light },
  { value: 'dark', label: 'Dark', Icon: Asleep },
  { value: 'system', label: 'System', Icon: Screen },
] as const;

type ThemeValue = (typeof OPTIONS)[number]['value'];

function isTheme(v: string): v is ThemeValue {
  return OPTIONS.some(o => o.value === v);
}

export function ThemeMenu() {
  const { theme, setTheme } = useTheme();
  const current = OPTIONS.find(o => o.value === theme) ?? OPTIONS[2];
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="sm" aria-label={`Theme: ${current.label}`}>
          <current.Icon aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuLabel>Theme</DropdownMenuLabel>
        <DropdownMenuRadioGroup value={theme} onValueChange={v => isTheme(v) && setTheme(v)}>
          {OPTIONS.map(o => (
            <DropdownMenuRadioItem key={o.value} value={o.value}>
              <o.Icon aria-hidden /> {o.label}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
