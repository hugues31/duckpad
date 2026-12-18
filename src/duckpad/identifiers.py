"""The grammar of the names project files persist: IDs, ports and parameters.

Node and template IDs name files and component IDs name files and folders, so an ID keeps to
characters every file system stores as is and never starts like a command-line option. Instance
paths join node IDs with `::` and output keys add `:port`, which an ID can therefore not contain.
"""

# Node, edge, component and template IDs.
ID = r"[A-Za-z0-9_][A-Za-z0-9_-]{0,99}"
# A Python template's ID ends with its file extension; an SQL template's omits the default `.sql`.
TEMPLATE_ID = rf"{ID}(?:\.py)?"
# Ports and parameters, which SQL templates and Python nodes use as identifiers.
PORT = r"[A-Za-z_]\w*"
