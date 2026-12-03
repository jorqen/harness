# Происхождение

Проверено 27.10.2026 по исходникам, а не по рекламному пересказу.
Методика адаптирована из Cloudflare security-audit-skill,
commit [c1c8a8c1471069fb0e188eeaff69b8e8db6564a8](https://github.com/cloudflare/security-audit-skill/tree/c1c8a8c1471069fb0e188eeaff69b8e8db6564a8).
На дату проверки это текущий `main` (commit от 14.09.2026).

Первичные части:

- [SKILL: modes, sandbox, evidence bar](https://github.com/cloudflare/security-audit-skill/blob/c1c8a8c1471069fb0e188eeaff69b8e8db6564a8/skills/security-audit/SKILL.md).
- [Reconnaissance: surfaces and controls](https://github.com/cloudflare/security-audit-skill/blob/c1c8a8c1471069fb0e188eeaff69b8e8db6564a8/skills/security-audit/RECONNAISSANCE.md).
- [Native/FFI boundaries](https://github.com/cloudflare/security-audit-skill/blob/c1c8a8c1471069fb0e188eeaff69b8e8db6564a8/skills/security-audit/MEMORY-SAFETY-AND-BINARY.md).
- [Browser boundaries](https://github.com/cloudflare/security-audit-skill/blob/c1c8a8c1471069fb0e188eeaff69b8e8db6564a8/skills/security-audit/CLIENT-SIDE.md).
- [Validation and reporting](https://github.com/cloudflare/security-audit-skill/blob/c1c8a8c1471069fb0e188eeaff69b8e8db6564a8/skills/security-audit/VALIDATION-AND-REPORTING.md).

Copyright (c) 2025–2026 Cloudflare, Inc.; upstream распространяется по MIT.
[Уведомление лицензии](../LICENSE.cloudflare) сохранено для адаптированной методики.
Тексты здесь сокращены и переработаны для штатных инструментов приложения;
upstream validators, schema, agent orchestration и код не устанавливались.
При обновлении сначала сравни исходный контракт, локальную адаптацию и лицензии;
не перезаписывай пакет плавающей upstream-версией.
