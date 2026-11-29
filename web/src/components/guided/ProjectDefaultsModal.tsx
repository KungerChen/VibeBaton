import { useI18n } from '../../i18n';
import { ProjectDefaults, type ProjectDefaultsProps } from '../settings/ProjectDefaults';
import { Modal } from '../ui/Modal';

export function ProjectDefaultsModal({ open, onClose, ...props }: ProjectDefaultsProps & { open: boolean; onClose(): void }) {
  const { messages } = useI18n();
  return open ? <Modal open title={messages.projectDefaults.title} onClose={onClose} wide><ProjectDefaults {...props} /></Modal> : null;
}
