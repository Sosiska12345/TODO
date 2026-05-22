import os
from dataclasses import dataclass
from typing import List, Optional
from sqlalchemy.orm import selectinload
from fastapi import FastAPI, HTTPException
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import declarative_base, relationship
from sqlalchemy import Column, Integer, String, Boolean, ForeignKey, select
from pydantic import BaseModel, computed_field
from dotenv import load_dotenv
import uvicorn

load_dotenv()

# Database setup
DATABASE_URL = f"postgresql+asyncpg://{os.getenv('DB_USER')}:{os.getenv('DB_PASSWORD')}@{os.getenv('DB_HOST')}:{os.getenv('DB_PORT')}/{os.getenv('DB_NAME')}"
Base = declarative_base()



class TodoList(Base):
    __tablename__ = "todo_lists"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    total_items = Column(Integer, default=0, nullable=False)
    completed_items = Column(Integer, default=0, nullable=False)
    items = relationship("Item", back_populates="todo_list", cascade="all, delete-orphan")


class Item(Base):
    __tablename__ = "items"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    text = Column(String)
    is_done = Column(Boolean, default=False)
    todo_list_id = Column(Integer, ForeignKey("todo_lists.id", ondelete="CASCADE"))
    todo_list = relationship("TodoList", back_populates="items")


# агрегат
@dataclass
class TodoItemEntity:
    """Сущность Item внутри агрегата"""
    id: Optional[int] = None
    name: str = ""
    text: str = ""
    is_done: bool = False


class TodoListAggregate:


    def __init__(self, id: Optional[int] = None, name: str = ""):
        self.id = id
        self.name = name
        self._items: List[TodoItemEntity] = []
        self._dirty = False

    @property
    def items(self) -> List[TodoItemEntity]:

        return list(self._items)

    @property
    def total_items(self) -> int:
        return len(self._items)

    @property
    def completed_items(self) -> int:
        return sum(1 for item in self._items if item.is_done)

    @property
    def is_dirty(self) -> bool:
        return self._dirty

    # Методы агрегата

    def add_item(self, name: str, text: str = "") -> TodoItemEntity:
        """Добавить новую задачу"""
        if not name or not name.strip():
            raise ValueError("Название задачи не может быть пустым")

        # Временный отрицательный ID для новых Item
        new_id = min((item.id for item in self._items if item.id and item.id > 0), default=0) - 1
        item = TodoItemEntity(id=new_id, name=name.strip(), text=text, is_done=False)
        self._items.append(item)
        self._dirty = True
        return item

    def remove_item(self, item_id: int) -> None:
        """Удалить задачу по ID"""
        original_count = len(self._items)
        self._items = [item for item in self._items if item.id != item_id]

        if len(self._items) == original_count:
            raise ValueError(f"Задача с id {item_id} не найдена")
        self._dirty = True

    def update_item_status(self, item_id: int, is_done: bool) -> None:
        """Обновить статус задачи"""
        for item in self._items:
            if item.id == item_id:
                if item.is_done != is_done:
                    item.is_done = is_done
                    self._dirty = True
                return
        raise ValueError(f"Задача с id {item_id} не найдена")

    def update_item_name(self, item_id: int, new_name: str) -> None:
        """Обновить название задачи"""
        if not new_name or not new_name.strip():
            raise ValueError("Название не может быть пустым")

        for item in self._items:
            if item.id == item_id:
                if item.name != new_name.strip():
                    item.name = new_name.strip()
                    self._dirty = True
                return
        raise ValueError(f"Задача с id {item_id} не найдена")

    def update_item_text(self, item_id: int, new_text: str) -> None:
        """Обновить описание задачи"""
        for item in self._items:
            if item.id == item_id:
                if item.text != new_text:
                    item.text = new_text
                    self._dirty = True
                return
        raise ValueError(f"Задача с id {item_id} не найдена")

    def update_name(self, new_name: str) -> None:
        """Обновить название списка"""
        if not new_name or not new_name.strip():
            raise ValueError("Название списка не может быть пустым")

        if self.name != new_name.strip():
            self.name = new_name.strip()
            self._dirty = True

    def clear_dirty(self) -> None:
        self._dirty = False


#репозиторий
class TodoListRepository:


    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_by_id(self, list_id: int) -> Optional[TodoListAggregate]:
        """Получить агрегат из БД"""
        result = await self.session.execute(
            select(TodoList)
            .options(selectinload(TodoList.items))
            .where(TodoList.id == list_id)
        )
        db_list = result.scalar_one_or_none()

        if not db_list:
            return None

        # Преобразуем модель в агрегат
        aggregate = TodoListAggregate(id=db_list.id, name=db_list.name)
        for db_item in db_list.items:
            aggregate._items.append(TodoItemEntity(
                id=db_item.id,
                name=db_item.name,
                text=db_item.text or "",
                is_done=db_item.is_done
            ))
        aggregate.clear_dirty()
        return aggregate
# все агрегаты
    async def get_all(self) -> List[TodoListAggregate]:

        result = await self.session.execute(
            select(TodoList).options(selectinload(TodoList.items))
        )
        db_lists = result.scalars().all()

        aggregates = []
        for db_list in db_lists:
            aggregate = TodoListAggregate(id=db_list.id, name=db_list.name)
            for db_item in db_list.items:
                aggregate._items.append(TodoItemEntity(
                    id=db_item.id,
                    name=db_item.name,
                    text=db_item.text or "",
                    is_done=db_item.is_done
                ))
            aggregate.clear_dirty()
            aggregates.append(aggregate)

        return aggregates

    async def save(self, aggregate: TodoListAggregate) -> None:
        """Сохранить агрегат в БД"""
        if aggregate.id is None:
            # СОЗДАНИЕ нового списка
            db_list = TodoList(name=aggregate.name)
            self.session.add(db_list)
            await self.session.flush()
            aggregate.id = db_list.id

            for item in aggregate._items:
                db_item = Item(
                    name=item.name,
                    text=item.text,
                    is_done=item.is_done,
                    todo_list_id=aggregate.id
                )
                self.session.add(db_item)
        else:
            # обновление существующего списка
            result = await self.session.execute(
                select(TodoList).where(TodoList.id == aggregate.id)
            )
            db_list = result.scalar_one_or_none()

            if db_list:
                db_list.name = aggregate.name

                # Получаем существующие Item из БД
                result = await self.session.execute(
                    select(Item).where(Item.todo_list_id == aggregate.id)
                )
                existing_items = {item.id: item for item in result.scalars().all()}

                # Обновляем или создаем Item
                for item in aggregate._items:
                    if item.id and item.id > 0 and item.id in existing_items:
                        # Обновляем существующий Item
                        db_item = existing_items[item.id]
                        db_item.name = item.name
                        db_item.text = item.text
                        db_item.is_done = item.is_done
                        del existing_items[item.id]
                    elif item.id and item.id > 0:
                        # Item с ID, но не найден в БД (новый с заданным ID)
                        db_item = Item(
                            id=item.id,
                            name=item.name,
                            text=item.text,
                            is_done=item.is_done,
                            todo_list_id=aggregate.id
                        )
                        self.session.add(db_item)
                    else:
                        # Новый Item (с временным ID)
                        db_item = Item(
                            name=item.name,
                            text=item.text,
                            is_done=item.is_done,
                            todo_list_id=aggregate.id
                        )
                        self.session.add(db_item)

                # Удаляем итем, которых нет в агрегате
                for db_item in existing_items.values():
                    await self.session.delete(db_item)

        # Обновляем статистику
        db_list.total_items = aggregate.total_items
        db_list.completed_items = aggregate.completed_items
        await self.session.commit()
        aggregate.clear_dirty()

    async def delete(self, list_id: int) -> bool:
        """Удалить список"""
        result = await self.session.execute(
            select(TodoList).where(TodoList.id == list_id)
        )
        db_list = result.scalar_one_or_none()

        if db_list:
            await self.session.delete(db_list)
            await self.session.commit()
            return True
        return False


# схемы
class TodoListCreate(BaseModel):
    name: str


class TodoListUpdate(BaseModel):
    name: Optional[str] = None


class TodoListResponse(BaseModel):
    id: int
    name: str
    items: List['ItemResponse'] = []

    @computed_field
    @property
    def progress(self) -> float:
        if self.items:
            completed = sum(1 for item in self.items if item.is_done)
            return round((completed / len(self.items)) * 100, 2)
        return 0.0


class ItemCreate(BaseModel):
    name: str
    text: Optional[str] = None
    is_done: bool = False


class ItemUpdate(BaseModel):
    name: Optional[str] = None
    text: Optional[str] = None
    is_done: Optional[bool] = None


class ItemResponse(BaseModel):
    id: int
    name: str
    text: Optional[str] = None
    is_done: bool
    todo_list_id: int



def aggregate_to_response(aggregate: TodoListAggregate) -> TodoListResponse:
    """Преобразует агрегат в модель для ответа"""
    return TodoListResponse(
        id=aggregate.id,
        name=aggregate.name,
        items=[
            ItemResponse(
                id=item.id if item.id and item.id > 0 else idx + 1,
                name=item.name,
                text=item.text,
                is_done=item.is_done,
                todo_list_id=aggregate.id
            )
            for idx, item in enumerate(aggregate.items)
        ]
    )


# routes
def init_todolist_routes(app: FastAPI, session_maker):
    @app.post("/todo-lists", response_model=TodoListResponse)
    async def create_todo_list(todo_list_data: TodoListCreate):
        async with session_maker() as db:
            repo = TodoListRepository(db)

            # 1. Создаем агрегат
            aggregate = TodoListAggregate(name=todo_list_data.name)

            # 2. Сохраняем через репозиторий
            await repo.save(aggregate)

            # 3. Возвращаем ответ
            return aggregate_to_response(aggregate)

    @app.get("/todo-lists", response_model=List[TodoListResponse])
    async def get_todo_lists():
        async with session_maker() as db:
            repo = TodoListRepository(db)
            aggregates = await repo.get_all()
            return [aggregate_to_response(agg) for agg in aggregates]

    @app.get("/todo-lists/{todo_list_id}", response_model=TodoListResponse)
    async def get_todo_list(todo_list_id: int):
        async with session_maker() as db:
            repo = TodoListRepository(db)
            aggregate = await repo.get_by_id(todo_list_id)

            if not aggregate:
                raise HTTPException(404, "TodoList not found")

            return aggregate_to_response(aggregate)

    @app.put("/todo-lists/{todo_list_id}", response_model=TodoListResponse)
    async def update_todo_list(todo_list_id: int, todo_list_data: TodoListUpdate):
        async with session_maker() as db:
            repo = TodoListRepository(db)


            aggregate = await repo.get_by_id(todo_list_id)
            if not aggregate:
                raise HTTPException(404, "TodoList not found")


            if todo_list_data.name:
                aggregate.update_name(todo_list_data.name)

            await repo.save(aggregate)

            return aggregate_to_response(aggregate)

    @app.delete("/todo-lists/{todo_list_id}")
    async def delete_todo_list(todo_list_id: int):
        async with session_maker() as db:
            repo = TodoListRepository(db)
            deleted = await repo.delete(todo_list_id)

            if not deleted:
                raise HTTPException(404, "TodoList not found")

            return {"message": "Deleted"}


def init_item_routes(app: FastAPI, session_maker):
    @app.post("/todo-lists/{todo_list_id}/items", response_model=ItemResponse)
    async def create_item(todo_list_id: int, item_data: ItemCreate):
        async with session_maker() as db:
            repo = TodoListRepository(db)


            aggregate = await repo.get_by_id(todo_list_id)
            if not aggregate:
                raise HTTPException(404, "TodoList not found")


            new_item = aggregate.add_item(item_data.name, item_data.text or "")


            await repo.save(aggregate)


            for item in aggregate.items:
                if item.name == new_item.name and item.id != new_item.id:
                    return ItemResponse(
                        id=item.id,
                        name=item.name,
                        text=item.text,
                        is_done=item.is_done,
                        todo_list_id=aggregate.id
                    )

            return ItemResponse(
                id=len(aggregate.items),
                name=new_item.name,
                text=new_item.text,
                is_done=new_item.is_done,
                todo_list_id=aggregate.id
            )

    @app.get("/items/{item_id}", response_model=ItemResponse)
    async def get_item(item_id: int):
        async with session_maker() as db:
            result = await db.execute(select(Item).where(Item.id == item_id))
            db_item = result.scalar_one_or_none()

            if not db_item:
                raise HTTPException(404, "Item not found")

            return ItemResponse(
                id=db_item.id,
                name=db_item.name,
                text=db_item.text,
                is_done=db_item.is_done,
                todo_list_id=db_item.todo_list_id
            )

    @app.put("/items/{item_id}", response_model=ItemResponse)
    async def update_item(item_id: int, item_data: ItemUpdate):
        async with session_maker() as db:

            result = await db.execute(select(Item).where(Item.id == item_id))
            db_item = result.scalar_one_or_none()
            if not db_item:
                raise HTTPException(404, "Item not found")

            repo = TodoListRepository(db)


            aggregate = await repo.get_by_id(db_item.todo_list_id)
            if not aggregate:
                raise HTTPException(404, "TodoList not found")


            if item_data.name is not None:
                aggregate.update_item_name(item_id, item_data.name)
            if item_data.text is not None:
                aggregate.update_item_text(item_id, item_data.text or "")
            if item_data.is_done is not None:
                aggregate.update_item_status(item_id, item_data.is_done)


            await repo.save(aggregate)


            for item in aggregate.items:
                if item.id == item_id:
                    return ItemResponse(
                        id=item.id,
                        name=item.name,
                        text=item.text,
                        is_done=item.is_done,
                        todo_list_id=aggregate.id
                    )

            raise HTTPException(404, "Item not found after update")

    @app.delete("/items/{item_id}")
    async def delete_item(item_id: int):
        async with session_maker() as db:
            # Находим ID списка
            result = await db.execute(select(Item).where(Item.id == item_id))
            db_item = result.scalar_one_or_none()
            if not db_item:
                raise HTTPException(404, "Item not found")

            repo = TodoListRepository(db)


            aggregate = await repo.get_by_id(db_item.todo_list_id)
            if not aggregate:
                raise HTTPException(404, "TodoList not found")


            aggregate.remove_item(item_id)


            await repo.save(aggregate)

            return {"message": "Deleted"}

    @app.get("/todo-lists/{todo_list_id}/items", response_model=List[ItemResponse])
    async def get_items_by_list(todo_list_id: int):
        async with session_maker() as db:
            repo = TodoListRepository(db)
            aggregate = await repo.get_by_id(todo_list_id)

            if not aggregate:
                raise HTTPException(404, "TodoList not found")

            return [
                ItemResponse(
                    id=item.id if item.id and item.id > 0 else idx + 1,
                    name=item.name,
                    text=item.text,
                    is_done=item.is_done,
                    todo_list_id=aggregate.id
                )
                for idx, item in enumerate(aggregate.items)
            ]



def bootstrap(app: FastAPI):
    engine = create_async_engine(DATABASE_URL)
    AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    @app.on_event("startup")
    async def create_tables():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        print("✅ База данных готова")

    init_todolist_routes(app, AsyncSessionLocal)
    init_item_routes(app, AsyncSessionLocal)



if __name__ == "__main__":
    app = FastAPI()
    bootstrap(app)
    uvicorn.run(app, host="0.0.0.0", port=8000)