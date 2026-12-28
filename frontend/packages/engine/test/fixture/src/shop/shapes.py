class Base:
    def finish(self):
        return self.area()

    def area(self):
        return 0


class Square(Base):
    def area(self):
        return self.side

    @property
    def side(self):
        return 4

    @classmethod
    def unit(cls):
        return cls()
