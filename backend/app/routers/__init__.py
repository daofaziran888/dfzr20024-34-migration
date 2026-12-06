"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import catalog_migration, cross_module, resource

# 迁移专用路由包含 /api/catalog-migration 与 /api/catalog/migration 等固定路径，
# 必须先于通用的 /api/{module} 资源路由注册，避免被动态路径抢先匹配。
ROUTERS = [cross_module, catalog_migration, resource]
