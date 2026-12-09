SELECT
    d.project AS "Projekt:Link/Project:170",
    COALESCE(t.subject, 'Ohne Vorgang') AS "Vorgang:Data:220",
    d.custom_rs_report_employee AS "Mitarbeiter:Link/Employee:160",
    SUM(d.hours) AS "Stunden:Float:100",
    SUM(d.costing_amount) AS "Kosten CHF:Currency:130",
    SUM(d.billing_amount) AS "Verrechenbar CHF:Currency:140"
FROM `tabTimesheet Detail` d
JOIN `tabTimesheet` s ON s.name = d.parent
LEFT JOIN `tabTask` t ON t.name = d.task
WHERE s.docstatus = 1 AND d.parenttype = 'Timesheet'
    AND s.custom_rs_entry_type = 'Arbeitsrapport'
    AND s.custom_rs_report_id LIKE 'RS-RAP:%%'
    AND s.currency = 'CHF'
    AND d.project = %(project)s
    AND d.custom_rs_report_date BETWEEN %(from_date)s AND %(to_date)s
GROUP BY d.project, d.task, t.subject, d.custom_rs_report_employee
ORDER BY COALESCE(t.subject, 'Ohne Vorgang'), d.custom_rs_report_employee
