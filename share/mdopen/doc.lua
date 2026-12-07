-- doc.lua — small HTML-writer conveniences shared by every rendered doc.
--
-- 1. Wrap each table in a horizontal-scroll container, so a table that is
--    wider than the prose column scrolls itself instead of the whole page
--    (or, worse, squashing its cells into towers).
-- 2. If the document has no `title` metadata, use its first H1 for <title>.
--    The H1 itself stays in the body; template.html5 never renders a title
--    block, so nothing is duplicated.

function Table(tbl)
  return pandoc.Div({ tbl }, pandoc.Attr('', { 'table-wrap' }, { tabindex = '0' }))
end

function Pandoc(doc)
  local has_title = doc.meta.title ~= nil
    and pandoc.utils.stringify(doc.meta.title) ~= ''
  if not has_title then
    for _, blk in ipairs(doc.blocks) do
      if blk.t == 'Header' and blk.level == 1 then
        doc.meta.title = pandoc.MetaInlines(blk.content)
        break
      end
    end
  end
  return doc
end
