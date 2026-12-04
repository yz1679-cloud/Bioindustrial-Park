"""Project ATT stream connections onto equipment blocks for presentation."""
from pathlib import Path


REACTOR_LABEL = "U2 · ATT reactor\nFeed and NaOH mixing"


def equipment_connections(system):
    """Map the internal mixing substep to the reactor without changing streams."""
    units = {u.ID: u for u in system.units if u not in system.facilities}
    blocks = {ID: u.line for ID, u in units.items() if ID != 'M1'}
    blocks['U2'] = REACTOR_LABEL
    edges = []
    for stream in system.streams:
        if not stream.F_mass:
            continue
        upstream = getattr(stream.source, 'ID', None)
        downstream = getattr(stream.sink, 'ID', None)
        if upstream not in units and downstream not in units:
            continue
        src = 'U2' if upstream == 'M1' else upstream
        dst = 'U2' if downstream == 'M1' else downstream
        if src == dst:
            continue
        edges.append((src, dst, stream.ID))
    return blocks, edges


def export(system, destination):
    """Write the aggregated process diagram using the simulated connections."""
    export_connections(*equipment_connections(system), destination)


def export_connections(blocks, edges, destination):
    """Render an already captured equipment projection."""
    from graphviz import Digraph

    dest = Path(destination)
    recovery = 'On' if 'RO1' in blocks else 'Off'
    graph = Digraph(graph_attr={'rankdir': 'LR', 'bgcolor': 'transparent',
                               'label': f'REO Recovery {recovery}', 'labelloc': 't',
                               'fontname': 'Arial'},
                    node_attr={'shape': 'box', 'style': 'rounded,filled',
                               'fillcolor': '#eef5f2', 'fontname': 'Arial'},
                    edge_attr={'fontname': 'Arial', 'fontsize': '9'})
    labels = {'LC1': 'REE leaching', 'LC2': 'REE precipitation', 'RO1': 'REO roasting'}
    for ID, label in blocks.items():
        label = labels.get(ID, label)
        graph.node(ID, label if ID == 'U2' else f'{ID} · {label}')
    for src, dst, stream in edges:
        if src not in blocks:
            src = f'feed_{stream}'
            graph.node(src, stream.replace('_', ' '), shape='oval', fillcolor='white')
        if dst not in blocks:
            dst = f'product_{stream}'
            label = 'REO-containing coproduct' if stream == 'ree_product' else stream.replace('_', ' ')
            graph.node(dst, label, shape='oval', fillcolor='white')
        internal = src in blocks and dst in blocks
        graph.edge(src, dst, stream.replace('_', ' ') if internal else '',
                   style='dashed' if stream == 'naoh_recycle' else 'solid')
    dest.write_bytes(graph.pipe(format=dest.suffix.lstrip('.')))
