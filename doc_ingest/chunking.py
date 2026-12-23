"""Parent-child chunking, as in the course notebook (Chunking_MASTER_Notebook, section 17).

  parent  a large chunk of one page: what the answer model reads
  child   small chunks of a parent: what the search matches (embedded)
linked by the parent's position (its database ID once saved).

Both use RecursiveCharacterTextSplitter (paragraph -> line -> sentence ->
word -> character). Parents never cross a page, so each keeps its page number.
Sizes are in characters: a policy schedule's section or table fits in a
parent; a child is about one or two sentences or a few table rows.
"""

from langchain_text_splitters import RecursiveCharacterTextSplitter

PARENT_SIZE, PARENT_OVERLAP = 1500, 150
CHILD_SIZE, CHILD_OVERLAP = 300, 50

parent_splitter = RecursiveCharacterTextSplitter(chunk_size=PARENT_SIZE, chunk_overlap=PARENT_OVERLAP)
child_splitter = RecursiveCharacterTextSplitter(chunk_size=CHILD_SIZE, chunk_overlap=CHILD_OVERLAP)


def parents_and_children(pages: list[tuple[int, str]]) -> list[dict]:
    """[(page, markdown)] -> [{page, text, children: [text, ...]}]."""
    parents = []
    for page, markdown in pages:
        for parent in parent_splitter.split_text(markdown):
            children = child_splitter.split_text(parent)
            if children:
                parents.append({"page": page, "text": parent, "children": children})
    return parents
