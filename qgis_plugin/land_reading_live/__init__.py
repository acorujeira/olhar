def classFactory(iface):
    from .plugin import LivePlugin
    return LivePlugin(iface)
