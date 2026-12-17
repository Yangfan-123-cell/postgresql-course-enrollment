EXPLAIN (ANALYZE, BUFFERS)
SELECT e.id, u.student_no, u.name, e.created_at
FROM enrollments e
JOIN users u ON u.id = e.student_id
WHERE e.section_id = 1 AND e.status = 'ACTIVE'
ORDER BY e.created_at, e.id;
CREATE INDEX idx_enrollments_section_status ON enrollments (section_id, status);